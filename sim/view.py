"""The read-only layer between a run's database and the web page.

Every function takes an open connection (row_factory = sqlite3.Row) and only SELECTs:
nothing here writes, and nothing calls db.connect(), which runs the schema script.
The results are plain dicts and lists, so json.dumps can send them as they are.
Everything works for any saved tick, not just the newest, so replay can use it too.
"""
import json
import sqlite3
from datetime import datetime

from sim.actions import CONTINUE
from sim.clock import SECONDS_PER_DAY, TIME_FORMAT

RUNNING_SECONDS = 120       # a tick saved at most this many real seconds ago = the run is running


def latest_tick(conn: sqlite3.Connection) -> int | None:
    """The newest saved tick, or None if nothing is saved yet."""
    # MAX over no rows gives one row holding NULL, which Python reads as None
    return conn.execute("SELECT MAX(tick) FROM world_state").fetchone()[0]


def state_at(conn: sqlite3.Connection, tick: int) -> dict | None:
    """Everything saved for this tick, as plain dicts and lists; None if the tick isn't saved."""
    row = conn.execute("SELECT * FROM world_state WHERE tick = ?", (tick,)).fetchone()
    if row is None:
        return None
    places = _places(conn)
    return {
        "tick": row["tick"],
        "sim_time": row["sim_time"],
        "day": row["day"],
        "saved_at": row["saved_at"],
        "cost_usd": _cost_until(conn, tick),
        "places": places,
        "hearth": {
            "wood": row["hearth_wood"],
            "burning": bool(row["hearth_burning"]),
            "burn": row["hearth_burn"],
        },
        # parses JSON-formatted string to a Python object -> reverse = json.dumps
        "storage": json.loads(row["storage"]),
        "bushes": json.loads(row["bushes"]),
        "plots": json.loads(row["plots"]),
        "agents": _agents_at(conn, tick, places),
    }


# --- the parts of state_at ---

def _places(conn: sqlite3.Connection) -> dict:
    """The run's own places, from the settings saved with it:
    {"house": [9, 9, "H"]} -> {"house": {"x": 9, "y": 9, "symbol": "H"}}."""
    saved = json.loads(conn.execute("SELECT settings FROM run_info").fetchone()["settings"])
    return {name: {"x": x, "y": y, "symbol": symbol}
            for name, (x, y, symbol) in saved["PLACES"].items()}


def _cost_until(conn: sqlite3.Connection, tick: int) -> float:
    """What the model calls up to and including this tick cost, in USD.
    Rows with tick NULL fail the WHERE; failed calls (cost NULL) are skipped by SUM."""
    total = conn.execute(
        "SELECT COALESCE(SUM(cost_usd), 0.0) FROM llm_calls WHERE tick <= ?", (tick,)
    ).fetchone()[0]
    return float(total)


def _agents_at(conn: sqlite3.Connection, tick: int, places: dict) -> list[dict]:
    """One dict per agent at this tick, in the order they were saved (as db.load_world reads them)."""
    ages = {r["name"]: r["age"] for r in conn.execute("SELECT name, age FROM agents")}
    agents = []
    for a in conn.execute("SELECT * FROM agent_state WHERE tick = ? ORDER BY rowid", (tick,)):
        action = None
        if a["current_action"] is not None:
            action = {
                "name": a["current_action"],
                "target": a["current_target"],
                "amount": a["current_amount"],
                "progress": a["progress"],
                "duration": a["duration"],
            }
        x, y = _position(a["place"], action, places)
        agents.append({
            "name": a["agent"],
            "age": ages.get(a["agent"]),
            "place": a["place"],
            "x": x,
            "y": y,
            "hunger": a["hunger"],
            "energy": a["energy"],
            "social": a["social"],
            "asleep": bool(a["asleep"]),
            "dead": bool(a["dead"]),
            "starving": a["starving"],
            "talk_lines": a["talk_lines"],
            "action": action,
            "carrying": {item: n for item, n in json.loads(a["carrying"]).items() if n > 0},
        })
    return agents


def _position(place: str, action: dict | None, places: dict) -> tuple[float, float]:
    """Where to draw the agent. On a place: that place. Walking ("go"): agent.place is still
    the start until the walk ends, so the point is moved along the straight line to the
    target by progress / duration. Display only: real walking has no in-between spots."""
    start = places[place]
    x, y = float(start["x"]), float(start["y"])
    if action is None or action["name"] != "go" or action["target"] not in places:
        return x, y
    end = places[action["target"]]
    progress, duration = action["progress"], action["duration"]
    if duration <= 0 or progress >= duration:
        return float(end["x"]), float(end["y"])
    share = progress / duration           # / always gives a float in Python 3
    return x + (end["x"] - x) * share, y + (end["y"] - y) * share


def _run_settings(conn: sqlite3.Connection) -> dict:
    """All settings the run was started with (run_info.settings), not today's sim/settings.py."""
    return json.loads(conn.execute("SELECT settings FROM run_info").fetchone()["settings"])


# --- the status line ---

def run_status(conn: sqlite3.Connection, now: datetime) -> dict | None:
    """Is the run running, stopped or finished? Always about the newest saved tick.
    None if nothing is saved yet. `now` is the real local time (a parameter, so tests can fix it)."""
    row = conn.execute(
        "SELECT tick, saved_at FROM world_state ORDER BY tick DESC LIMIT 1"
    ).fetchone()
    if row is None:
        return None
    saved = _run_settings(conn)
    # main.py loops while not clock.is_finished(), i.e. while ticks * TICK_SECONDS < SIM_DAYS days,
    # and saves the snapshot after every step: the last saved tick is the first one that is finished
    run_seconds = saved["SIM_DAYS"] * SECONDS_PER_DAY
    last_tick = -(-run_seconds // saved["TICK_SECONDS"])          # division rounded up
    since = int((now - datetime.strptime(row["saved_at"], TIME_FORMAT)).total_seconds())
    if row["tick"] >= last_tick:
        status = "finished"
    elif since <= RUNNING_SECONDS:
        status = "running"
    else:
        status = "stopped"
    return {
        "status": status,
        "latest_tick": row["tick"],
        "saved_at": row["saved_at"],
        "seconds_since_save": since,
    }


# --- the Logs tab ---

def logs(conn: sqlite3.Connection, tick: int) -> list[dict]:
    """The technical log up to and including `tick`, oldest first: one "hour" entry per village
    hour, plus "api_error", "invalid_answer" and "fallback" entries. Rows with tick NULL never appear
    (tick <= ? is never true for NULL)."""
    first = conn.execute("SELECT MIN(tick) FROM world_state").fetchone()[0]
    if first is None or tick < first:
        return []
    per_hour = 3600 // _run_settings(conn)["TICK_SECONDS"]       # 120 ticks of 30 s

    # every entry gets a sort key (tick, group, id, sub); group 0 = the hour line, 1 = llm_calls,
    # 2 = actions: llm.call commits its row during the step, save_tick writes actions after it
    keyed: list[tuple[tuple, dict]] = []

    # one GROUP BY for all hours: (tick - first) / per_hour is the hour number (integer division)
    hours = {r["hour"]: r for r in conn.execute(
        "SELECT (tick - ?) / ? AS hour, COUNT(*) AS calls, COALESCE(SUM(cost_usd), 0.0) AS cost, "
        "COUNT(error) AS errors "                                 # COUNT(column) skips NULLs
        "FROM llm_calls WHERE tick >= ? AND tick <= ? GROUP BY hour",
        (first, per_hour, first, tick),
    )}
    starts = conn.execute(
        "SELECT tick, sim_time FROM world_state WHERE tick >= ? AND tick <= ? AND (tick - ?) % ? = 0",
        (first, tick, first, per_hour),
    )
    for start in starts:
        h = hours.get((start["tick"] - first) // per_hour)
        keyed.append(((start["tick"], 0, 0, 0), {
            "kind": "hour", "tick": start["tick"], "sim_time": start["sim_time"],
            "calls": h["calls"] if h else 0,
            "cost_usd": float(h["cost"]) if h else 0.0,
            "errors": h["errors"] if h else 0,
        }))

    # failed attempts; LEFT JOIN: sim_time is None if that tick has no snapshot, the row still shows
    for r in conn.execute(
        "SELECT c.id, c.tick, w.sim_time, c.agent, c.purpose, c.error FROM llm_calls c "
        "LEFT JOIN world_state w ON w.tick = c.tick WHERE c.error IS NOT NULL AND c.tick <= ?",
        (tick,),
    ):
        keyed.append(((r["tick"], 1, r["id"], 1), {
            "kind": "api_error", "tick": r["tick"], "sim_time": r["sim_time"],
            "agent": r["agent"], "purpose": r["purpose"], "error": r["error"],
        }))

    # invalid answers: one per (tick, agent), at the first decide-retry row. A retry that fails
    # with an API error is logged again for every attempt, but it was still one invalid answer.
    for r in conn.execute(
        "SELECT c.id, c.tick, w.sim_time, c.agent FROM llm_calls c "
        "LEFT JOIN world_state w ON w.tick = c.tick "
        "WHERE c.id IN (SELECT MIN(id) FROM llm_calls WHERE purpose = 'decide-retry' "
        "               AND tick <= ? GROUP BY tick, agent)",
        (tick,),
    ):
        keyed.append(((r["tick"], 1, r["id"], 0), {          # sub 0: before an api_error of the same row
            "kind": "invalid_answer", "tick": r["tick"], "sim_time": r["sim_time"], "agent": r["agent"],
        }))

    for r in conn.execute(
        "SELECT a.id, a.tick, w.sim_time, a.agent, a.action, a.target, a.reason FROM actions a "
        "LEFT JOIN world_state w ON w.tick = a.tick WHERE a.decided_by = 'fallback' AND a.tick <= ?",
        (tick,),
    ):
        keyed.append(((r["tick"], 2, r["id"], 0), {
            "kind": "fallback", "tick": r["tick"], "sim_time": r["sim_time"], "agent": r["agent"],
            "action": r["action"], "target": r["target"], "reason": r["reason"],
        }))

    keyed.sort(key=lambda pair: pair[0])        # like Java's Comparator on a tuple: field by field
    return [entry for _, entry in keyed]


# --- the Activity tab ---

_ACTIVITY_ORDER = {"decision": 0, "speech": 1, "note": 2, "summary": 3}


def activity(conn: sqlite3.Connection, tick: int, agent: str | None = None,
             limit: int = 200) -> list[dict]:
    """What the agents did up to and including `tick`, newest tick first, at most `limit` entries.
    Inside one tick: decisions, speech, notes, summaries, each in the order they were saved.
    agent given: only that agent's entries (speech: only what they said)."""
    # Every table is read in the final order (tick DESC, then id ASC) and cut to `limit`:
    # the merged top `limit` can only hold a table's own top `limit` rows, so nothing is missed
    who = " AND {col} = ?" if agent is not None else ""
    extra = (agent,) if agent is not None else ()
    tail = " ORDER BY x.tick DESC, x.id ASC LIMIT ?"
    join = " LEFT JOIN world_state w ON w.tick = x.tick WHERE x.tick <= ?"
    # sort key: newest tick first (-tick), then the kind order, then saved order (id)
    keyed: list[tuple[tuple, dict]] = []

    def add(kind: str, r: sqlite3.Row, speaker: str, **fields) -> None:
        keyed.append(((-r["tick"], _ACTIVITY_ORDER[kind], r["id"]),
                      {"kind": kind, "tick": r["tick"], "sim_time": r["sim_time"],
                       "agent": speaker, **fields}))

    for r in conn.execute(
        "SELECT x.*, w.sim_time FROM actions x" + join + " AND x.action != ?"
        + who.format(col="x.agent") + tail,
        (tick, CONTINUE, *extra, limit),
    ):
        add("decision", r, r["agent"], action=r["action"], target=r["target"], amount=r["amount"],
            decided_by=r["decided_by"], reason=r["reason"])
    for r in conn.execute(
        "SELECT x.*, w.sim_time FROM messages x" + join + who.format(col="x.speaker") + tail,
        (tick, *extra, limit),
    ):
        add("speech", r, r["speaker"], text=r["text"], listeners=json.loads(r["listeners"]))
    for r in conn.execute(
        "SELECT x.*, w.sim_time FROM notes x" + join + who.format(col="x.agent") + tail,
        (tick, *extra, limit),
    ):
        add("note", r, r["agent"], text=r["text"], important=bool(r["important"]))
    for r in conn.execute(
        "SELECT x.*, w.sim_time FROM memories x" + join + " AND x.kind = 'summary'"
        + who.format(col="x.agent") + tail,
        (tick, *extra, limit),
    ):
        add("summary", r, r["agent"], text=r["text"])

    keyed.sort(key=lambda pair: pair[0])
    return [entry for _, entry in keyed[:limit]]


if __name__ == "__main__":
    # In-memory database: free, fast, no API calls.
    import math
    from sim import db, settings
    from sim.action import Action
    from sim.world import create_world

    conn = db.connect(":memory:")

    # --- empty database ---
    assert latest_tick(conn) is None
    assert state_at(conn, 0) is None

    # --- tick 0 after start_run ---
    world = create_world()
    db.start_run(conn, world, name="test", brain="rules")
    assert latest_tick(conn) == 0
    s0 = state_at(conn, 0)
    assert s0["tick"] == 0 and s0["day"] == world.clock.day()
    assert s0["sim_time"] == world.clock.now().strftime("%Y-%m-%d %H:%M:%S")
    assert s0["places"] == {name: {"x": x, "y": y, "symbol": sym}
                            for name, (x, y, sym) in settings.PLACES.items()}
    assert s0["storage"] == world.storage.items
    assert s0["hearth"] == {"wood": world.hearth.wood, "burning": world.hearth.burning,
                            "burn": world.hearth.burn}
    assert s0["bushes"] == {n: {"berries": b.berries, "growth": b.growth} for n, b in world.bushes.items()}
    assert s0["plots"] == [{"state": p.state.value, "growth": p.growth, "crop": p.crop.items}
                           for p in world.plots]
    assert [a["name"] for a in s0["agents"]] == [a.name for a in world.agents]
    for shown, agent in zip(s0["agents"], world.agents):
        assert shown["age"] == agent.age and shown["place"] == agent.place
        assert math.isclose(shown["hunger"], agent.hunger)
        assert math.isclose(shown["energy"], agent.energy)
        assert math.isclose(shown["social"], agent.social)
        assert shown["action"] is None
    assert s0["cost_usd"] == 0.0

    # saved_at is exactly what world_state holds
    raw = conn.execute("SELECT saved_at FROM world_state WHERE tick = 0").fetchone()[0]
    assert s0["saved_at"] == raw

    # --- a tick that doesn't exist; latest_tick follows new saves ---
    assert state_at(conn, 1) is None and state_at(conn, -1) is None

    ana, ben, vera, leo, mia = world.agents
    house = settings.PLACES["house"]
    forest = settings.PLACES["forest"]

    # tick 1: Ben starts walking to the forest (progress 0), Leo is dead, Vera asleep,
    # Mia carries berries 0 and wood 2
    world.clock.advance()
    ben.place = "house"
    ben.current, ben.progress, ben.duration = Action("go", "forest"), 0, 900
    leo.dead = True
    vera.asleep = True
    mia.carrying.items = {"berries": 0, "wood": 2}
    ana.carrying.items = {"berries": 0}
    db.save_tick(conn, world, [], [])
    assert latest_tick(conn) == 1

    s1 = state_at(conn, 1)
    shown = {a["name"]: a for a in s1["agents"]}
    assert (shown["Ben"]["x"], shown["Ben"]["y"]) == (float(house[0]), float(house[1]))   # exactly at the start
    assert shown["Ben"]["action"] == {"name": "go", "target": "forest", "amount": 1,
                                      "progress": 0, "duration": 900}
    assert shown["Leo"]["dead"] is True and shown["Vera"]["asleep"] is True
    assert shown["Ana"]["carrying"] == {}
    assert shown["Mia"]["carrying"] == {"wood": 2}
    # a non-walking agent sits exactly on its place
    ana_place = settings.PLACES[shown["Ana"]["place"]]
    assert (shown["Ana"]["x"], shown["Ana"]["y"]) == (float(ana_place[0]), float(ana_place[1]))

    # tick 2: halfway
    world.clock.advance()
    ben.progress = 450
    db.save_tick(conn, world, [], [])
    ben2 = state_at(conn, 2)["agents"][1]
    assert math.isclose(ben2["x"], (house[0] + forest[0]) / 2)
    assert math.isclose(ben2["y"], (house[1] + forest[1]) / 2)

    # tick 3: progress >= duration (the walk ends during this step) -> the target
    world.clock.advance()
    ben.progress = 930
    db.save_tick(conn, world, [], [])
    ben3 = state_at(conn, 3)["agents"][1]
    assert (ben3["x"], ben3["y"]) == (float(forest[0]), float(forest[1]))

    # duration 0 -> the target too
    world.clock.advance()
    ben.progress, ben.duration = 0, 0
    db.save_tick(conn, world, [], [])
    ben4 = state_at(conn, 4)["agents"][1]
    assert (ben4["x"], ben4["y"]) == (float(forest[0]), float(forest[1]))
    assert latest_tick(conn) == 4

    # --- replay: an old tick still reads the same after newer ones are saved ---
    assert state_at(conn, 1) == s1
    assert state_at(conn, 0)["agents"][1]["action"] is None

    # --- cost: only calls up to this tick; tick NULL and failed (cost NULL) calls don't count ---
    with conn:
        conn.executemany(
            "INSERT INTO llm_calls (tick, purpose, prompt, system_prompt, cost_usd) VALUES (?, ?, '', '', ?)",
            [(1, "decide", 0.25), (2, "decide", 0.5), (2, "decide", None),
             (4, "decide", 1.0), (None, "interview", 8.0)],
        )
    assert state_at(conn, 0)["cost_usd"] == 0.0
    assert math.isclose(state_at(conn, 1)["cost_usd"], 0.25)
    assert math.isclose(state_at(conn, 3)["cost_usd"], 0.75)    # the tick-4 and NULL-tick calls are left out
    assert math.isclose(state_at(conn, 4)["cost_usd"], 1.75)

    # --- the whole thing goes through json.dumps and back ---
    text = json.dumps(state_at(conn, 2))
    assert json.loads(text)["agents"][1]["name"] == "Ben"
    print("state_at tests passed")

    from datetime import timedelta
    from sim.action import Decision
    from sim.actions import Message

    # ===== run_status =====
    conn = db.connect(":memory:")
    assert run_status(conn, datetime.now()) is None                 # nothing saved yet
    world = create_world()
    db.start_run(conn, world, name="status", brain="rules")

    def saved_at() -> datetime:
        raw = conn.execute("SELECT saved_at FROM world_state ORDER BY tick DESC LIMIT 1").fetchone()[0]
        return datetime.strptime(raw, TIME_FORMAT)

    st = run_status(conn, saved_at() + timedelta(seconds=119))
    assert st["status"] == "running" and st["latest_tick"] == 0 and st["seconds_since_save"] == 119
    assert run_status(conn, saved_at() + timedelta(seconds=120))["status"] == "running"   # "at most 120"
    assert run_status(conn, saved_at() + timedelta(seconds=121))["status"] == "stopped"

    # jump to the last tick of the run: the one main.py saves last, ticks * TICK_SECONDS == SIM_DAYS days
    last = settings.SIM_DAYS * SECONDS_PER_DAY // settings.TICK_SECONDS
    world.clock.ticks = last - 1
    db.save_tick(conn, world, [], [])
    assert run_status(conn, saved_at())["status"] == "running"      # one tick before the end: not finished
    world.clock.advance()
    assert world.clock.is_finished()                                 # the same rule as main.py's loop
    db.save_tick(conn, world, [], [])
    old = saved_at() + timedelta(days=10)
    st = run_status(conn, old)
    assert st["status"] == "finished" and st["latest_tick"] == last  # finished, however old saved_at is
    assert st["seconds_since_save"] == 10 * SECONDS_PER_DAY

    # SIM_DAYS comes from the run's own settings: one more day there and the run isn't finished
    with conn:
        conn.execute("UPDATE run_info SET settings = json_set(settings, '$.SIM_DAYS', ?)",
                     (settings.SIM_DAYS + 1,))
    assert run_status(conn, old)["status"] == "stopped"
    assert run_status(conn, saved_at())["status"] == "running"
    json.dumps(st)
    print("run_status tests passed")

    # ===== logs and activity: one run of 250 ticks =====
    conn = db.connect(":memory:")
    world = create_world()
    db.start_run(conn, world, name="logs", brain="ai")
    per_hour = 3600 // settings.TICK_SECONDS                         # 120
    assert per_hour == 120, "the tick numbers below assume 30 s ticks"

    def call_row(tick, agent, purpose, cost, error=None):
        with conn:
            conn.execute("INSERT INTO llm_calls (tick, agent, purpose, prompt, system_prompt, cost_usd, error) "
                         "VALUES (?, ?, ?, '', '', ?, ?)", (tick, agent, purpose, cost, error))

    def dec(tick, agent, name, by="ai", reason="", remember="", important=False):
        return Decision(tick, agent, Action(name), decided_by=by, reason=reason,
                        remember=remember, important=important)

    # what happens during step t (from snapshot t to t + 1): calls, then save_tick
    happens = {
        5: dict(calls=[("Ana", "decide", 0.1, None),
                       ("Ben", "decide", None, "APIConnectionError: no internet"),  # failed attempt...
                       ("Ben", "decide", 0.2, None)],                               # ...then it worked
                decisions=[dec(5, "Ana", "eat", reason="hungry", remember="berries low", important=True),
                           dec(5, "Ben", "rest", by="fallback", reason="fallback: no JSON object found"),
                           dec(5, "Leo", CONTINUE)],                                  # never in activity
                messages=[Message(5, "Ana", ["Ben", "Vera"], "hi"), Message(5, "Ben", ["Ana"], "hello")]),
        100: dict(summaries=[("Vera", "Yesterday was cold.")]),               # memories.tick = 100
        120: dict(calls=[("Ana", "decide", 0.3, None),                         # an invalid answer...
                         ("Ana", "decide-retry", None, "RateLimitError: slow down"),   # ...retry fails once
                         ("Ana", "decide-retry", 0.05, None)],                 # ...and is invalid again
                  decisions=[dec(120, "Ana", "rest", by="fallback", reason="fallback: bad action")]),
        200: dict(decisions=[dec(200, "Mia", "wake", remember="slept well")]),
        245: dict(calls=[("Mia", "decide", 1.0, "InternalServerError")]),
    }
    call_row(None, None, "interview", 9.0, "no tick")                 # tick NULL: never shown
    with conn:                                                         # a "day" memory: not a summary
        conn.execute("INSERT INTO memories (tick, agent, kind, text) VALUES (100, 'Leo', 'day', 'x')")

    snapshot_logs = snapshot_activity = None
    for t in range(250):
        h = happens.get(t, {})
        for agent, purpose, cost, error in h.get("calls", []):
            call_row(t, agent, purpose, cost, error)
        world.clock.advance()
        db.save_tick(conn, world, h.get("decisions", []), [], h.get("messages", []), h.get("summaries", []))
        if t + 1 == 131:          # replay check: keep what tick 131 looks like before more is saved
            snapshot_logs, snapshot_activity = logs(conn, 131), activity(conn, 131)
    assert latest_tick(conn) == 250

    # --- logs ---
    full = logs(conn, 250)
    hours = [e for e in full if e["kind"] == "hour"]
    assert [e["tick"] for e in hours] == [0, 120, 240]
    assert [(e["calls"], e["errors"]) for e in hours] == [(3, 1), (3, 1), (1, 1)]
    for e, cost in zip(hours, [0.3, 0.35, 1.0]):
        assert math.isclose(e["cost_usd"], cost)
    assert hours[1]["sim_time"] == conn.execute(
        "SELECT sim_time FROM world_state WHERE tick = 120").fetchone()[0]

    assert [(e["kind"], e["tick"]) for e in full] == [
        ("hour", 0),
        ("api_error", 5), ("fallback", 5),
        ("hour", 120), ("invalid_answer", 120), ("api_error", 120), ("fallback", 120),   # order in one tick
        ("hour", 240), ("api_error", 245),
    ]
    assert full[1] == {"kind": "api_error", "tick": 5, "sim_time": full[1]["sim_time"], "agent": "Ben",
                       "purpose": "decide", "error": "APIConnectionError: no internet"}
    assert full[1]["sim_time"] is not None
    assert full[2]["agent"] == "Ben" and full[2]["action"] == "rest" and full[2]["target"] is None
    assert full[2]["reason"] == "fallback: no JSON object found"
    assert full[4] == {"kind": "invalid_answer", "tick": 120, "sim_time": full[4]["sim_time"], "agent": "Ana"}
    assert full[5]["purpose"] == "decide-retry"
    assert "no tick" not in json.dumps(full)                           # the tick NULL row

    # rows after `tick` are left out, and the hour line only counts calls up to `tick`
    up_to_244 = logs(conn, 244)
    assert up_to_244 == full[:-2] + [dict(hours[2], calls=0, cost_usd=0.0, errors=0)]   # no tick 245 row
    assert [e["kind"] for e in logs(conn, 4)] == ["hour"]
    assert logs(conn, 0) == [dict(hours[0], calls=0, cost_usd=0.0, errors=0)]
    assert logs(conn, -1) == []

    # replay: tick 131 reads the same now that 119 more ticks are saved
    assert logs(conn, 131) == snapshot_logs
    assert [e["kind"] for e in snapshot_logs][-1] == "fallback"
    print("logs tests passed")

    # --- activity ---
    act = activity(conn, 250)
    assert [(e["kind"], e["tick"], e["agent"]) for e in act] == [
        ("decision", 200, "Mia"), ("note", 200, "Mia"),                # newest first
        ("decision", 120, "Ana"),
        ("summary", 100, "Vera"),                                      # the "day" memory is left out
        ("decision", 5, "Ana"), ("decision", 5, "Ben"),                # Leo's continue is left out
        ("speech", 5, "Ana"), ("speech", 5, "Ben"),
        ("note", 5, "Ana"),
    ]
    ana_eat = act[4]
    assert ana_eat == {"kind": "decision", "tick": 5, "sim_time": ana_eat["sim_time"], "agent": "Ana",
                       "action": "eat", "target": None, "amount": 1, "decided_by": "ai", "reason": "hungry"}
    assert act[6]["listeners"] == ["Ben", "Vera"] and act[6]["text"] == "hi"     # parsed to a list
    assert act[8]["important"] is True and act[1]["important"] is False         # parsed to bool
    assert act[3]["text"] == "Yesterday was cold."
    assert act[0]["sim_time"] == conn.execute(
        "SELECT sim_time FROM world_state WHERE tick = 200").fetchone()[0]

    # agent filter: speech only what that agent said, not what they heard
    ben = activity(conn, 250, agent="Ben")
    assert [(e["kind"], e["tick"]) for e in ben] == [("decision", 5), ("speech", 5)]
    assert ben[1]["text"] == "hello"
    assert activity(conn, 250, agent="Nobody") == []

    # limit: always the first entries of the full list, also when it cuts inside one tick
    for n in range(1, len(act) + 2):
        assert activity(conn, 250, limit=n) == act[:n]
    assert activity(conn, 250, limit=5)[-1]["agent"] == "Ana"         # tick 5: Ana's decision before Ben's

    # rows after `tick` are left out; replay of tick 131
    assert [e["tick"] for e in activity(conn, 150)] == [120, 100, 5, 5, 5, 5, 5]
    assert activity(conn, 131) == snapshot_activity == act[2:]
    assert activity(conn, 4) == []

    # --- all three go through json.dumps ---
    for value in (run_status(conn, datetime.now()), full, act, ben):
        assert json.loads(json.dumps(value)) == value
    print("activity tests passed")

    print("all view tests passed")
