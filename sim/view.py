"""The read-only layer between a run's database and the web page.

Every function takes an open connection (row_factory = sqlite3.Row) and only SELECTs:
nothing here writes, and nothing calls db.connect(), which runs the schema script.
The results are plain dicts and lists, so json.dumps can send them as they are.
Everything works for any saved tick, not just the newest, so replay can use it too.
"""
import json
import sqlite3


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

    print("all view tests passed")
