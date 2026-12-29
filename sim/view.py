"""The read-only layer between a run's database and the web page.

Every function takes an open connection (row_factory = sqlite3.Row) and only SELECTs:
nothing here writes, and nothing calls db.connect(), which runs the schema script.
The results are plain dicts and lists, so json.dumps can send them as they are.
Everything works for any saved tick, not just the newest, so replay can use it too.
"""
import json
import math
import sqlite3
from datetime import datetime, timedelta

from sim import settings                 # only for limits a run's own settings don't have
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
                "to": _column(a, "current_to"),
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


def _column(row: sqlite3.Row, name: str):
    """row[name], or None if the file has no such column: a run made before give has no current_to
    or to_agent, and the server opens files read-only, so they are never added there."""
    return row[name] if name in row.keys() else None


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


# --- the run picker ---

def overview(conn: sqlite3.Connection, now: datetime) -> dict | None:
    """One line of the run picker, from a few cheap queries; None if nothing is saved yet.
    day is the village day of the newest tick, as in the live page's header (it changes at midnight)."""
    status = run_status(conn, now)
    if status is None:
        return None
    tick = status["latest_tick"]
    run = conn.execute("SELECT name, brain FROM run_info").fetchone()
    first = conn.execute("SELECT sim_time FROM world_state ORDER BY tick LIMIT 1").fetchone()
    last = conn.execute("SELECT sim_time, day FROM world_state WHERE tick = ?", (tick,)).fetchone()
    return {
        "name": run["name"],
        "brain": run["brain"],
        "first_time": first["sim_time"],
        "last_time": last["sim_time"],
        "day": last["day"],
        "tick": tick,
        "finished": status["status"] == "finished",
        "cost_usd": _cost_until(conn, tick),
    }


# --- village hours: shared by the Logs and the Cost tab ---

def _hours(conn: sqlite3.Connection, tick: int) -> list[dict]:
    """One dict per village hour started by `tick`, oldest first: {"tick", "sim_time", "calls",
    "cost_usd", "errors"}, counting only the calls up to and including `tick`. An hour starts every
    3600 s of village time, counted from the first saved tick. [] if `tick` is before the first tick."""
    first = conn.execute("SELECT MIN(tick) FROM world_state").fetchone()[0]
    if first is None or tick < first:
        return []
    per_hour = 3600 // _run_settings(conn)["TICK_SECONDS"]       # 120 ticks of 30 s

    # one GROUP BY for all hours: (tick - first) / per_hour is the hour number (integer division)
    totals = {r["hour"]: r for r in conn.execute(
        "SELECT (tick - ?) / ? AS hour, COUNT(*) AS calls, COALESCE(SUM(cost_usd), 0.0) AS cost, "
        "COUNT(error) AS errors "                                 # COUNT(column) skips NULLs
        "FROM llm_calls WHERE tick >= ? AND tick <= ? GROUP BY hour",
        (first, per_hour, first, tick),
    )}
    starts = conn.execute(
        "SELECT tick, sim_time FROM world_state WHERE tick >= ? AND tick <= ? AND (tick - ?) % ? = 0",
        (first, tick, first, per_hour),
    )
    hours = []
    for start in starts:
        h = totals.get((start["tick"] - first) // per_hour)
        hours.append({
            "tick": start["tick"], "sim_time": start["sim_time"],
            "calls": h["calls"] if h else 0,
            "cost_usd": float(h["cost"]) if h else 0.0,
            "errors": h["errors"] if h else 0,
        })
    return hours


# --- the Logs tab ---

# run_log kinds that describe the saved snapshot (sim/limits.py): before the step that follows it
_SNAPSHOT_KINDS = ("cost_warning", "cost_stop", "fallback_stop")


def logs(conn: sqlite3.Connection, tick: int) -> list[dict]:
    """The technical log up to and including `tick`, oldest first: one "hour" entry per village
    hour, plus "api_error", "invalid_answer" and "fallback" entries, and the run_log rows
    ("cost_warning", "cost_stop", "fallback_stop", "model_unavailable", "interrupted").
    Rows with tick NULL never appear (tick <= ? is never true for NULL)."""
    # every entry gets a sort key (tick, group, id, sub). Groups inside one tick:
    # 0 = the hour line
    # 1 = cost_warning, cost_stop, fallback_stop: they are about snapshot `tick`, before the step after it
    # 2 = llm_calls: llm.call commits its row during the step
    # 3 = model_unavailable, interrupted: after the calls (the API errors that caused the stop come first)
    # 4 = actions: save_tick writes them after the step
    keyed: list[tuple[tuple, dict]] = []

    for hour in _hours(conn, tick):
        keyed.append(((hour["tick"], 0, 0, 0), {"kind": "hour", **hour}))   # ** = copy every key in

    # run_log: main.py's warnings and stops. A run file made before step 5.4 has no such table, and the
    # server opens files read-only, so db.connect() never adds it there: ask sqlite_master first
    has_run_log = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'run_log'").fetchone() is not None
    if has_run_log:
        for r in conn.execute(
            "SELECT l.id, l.tick, w.sim_time, l.kind, l.detail, l.created_at FROM run_log l "
            "LEFT JOIN world_state w ON w.tick = l.tick WHERE l.tick <= ?",
            (tick,),
        ):
            group = 1 if r["kind"] in _SNAPSHOT_KINDS else 3
            keyed.append(((r["tick"], group, r["id"], 0), {
                "kind": r["kind"], "tick": r["tick"], "sim_time": r["sim_time"],
                "detail": r["detail"], "created_at": r["created_at"],
            }))

    # failed attempts; LEFT JOIN: sim_time is None if that tick has no snapshot, the row still shows
    for r in conn.execute(
        "SELECT c.id, c.tick, w.sim_time, c.agent, c.purpose, c.error FROM llm_calls c "
        "LEFT JOIN world_state w ON w.tick = c.tick WHERE c.error IS NOT NULL AND c.tick <= ?",
        (tick,),
    ):
        keyed.append(((r["tick"], 2, r["id"], 1), {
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
        keyed.append(((r["tick"], 2, r["id"], 0), {          # sub 0: before an api_error of the same row
            "kind": "invalid_answer", "tick": r["tick"], "sim_time": r["sim_time"], "agent": r["agent"],
        }))

    for r in conn.execute(
        "SELECT a.id, a.tick, w.sim_time, a.agent, a.action, a.target, a.reason FROM actions a "
        "LEFT JOIN world_state w ON w.tick = a.tick WHERE a.decided_by = 'fallback' AND a.tick <= ?",
        (tick,),
    ):
        keyed.append(((r["tick"], 4, r["id"], 0), {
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
            to=_column(r, "to_agent"), decided_by=r["decided_by"], reason=r["reason"])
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


# --- the Cost tab ---

# the four kinds of tokens: (name on the page, llm_calls column, the run's price setting)
_TOKEN_TYPES = [
    ("input", "input_tokens", "LLM_PRICE_INPUT"),               # the uncached part of the prompt
    ("cache_write", "cache_write_tokens", "LLM_PRICE_CACHE_WRITE"),
    ("cache_read", "cache_read_tokens", "LLM_PRICE_CACHE_READ"),
    ("output", "output_tokens", "LLM_PRICE_OUTPUT"),
]


def costs(conn: sqlite3.Connection, tick: int) -> dict | None:
    """What the model calls cost up to and including `tick`, split every way the Cost tab shows it.
    None if `tick` isn't saved. Prices and limits are the run's own (run_info.settings); a limit
    the run doesn't have (runs made before the limits existed) comes from sim/settings.py.
    Rows with tick NULL never count (tick <= ? is never true for NULL); failed calls cost 0."""
    if conn.execute("SELECT 1 FROM world_state WHERE tick = ?", (tick,)).fetchone() is None:
        return None
    saved = _run_settings(conn)
    run_cost = _cost_until(conn, tick)

    def cost_where(condition: str, *values) -> float:
        """SUM(cost_usd) of the calls up to `tick` that also match `condition`."""
        return float(conn.execute(
            "SELECT COALESCE(SUM(cost_usd), 0.0) FROM llm_calls WHERE tick <= ? AND " + condition,
            (tick, *values),
        ).fetchone()[0])

    # --- tokens: one query for all four sums; NULL (a failed call) counts as 0 ---
    sums = conn.execute(
        "SELECT " + ", ".join(f"SUM(COALESCE({column}, 0))" for _, column, _ in _TOKEN_TYPES)
        + " FROM llm_calls WHERE tick <= ?", (tick,),
    ).fetchone()
    tokens = {}
    for (name, _, price), total in zip(_TOKEN_TYPES, sums):
        total = total or 0                          # SUM over no rows is NULL
        tokens[name] = {"tokens": total, "cost": total * saved[price] / 1_000_000}   # prices: $ per million

    # --- the cache: what the same tokens would have cost if every prompt token was normal input ---
    prompt_tokens = sum(tokens[name]["tokens"] for name in ("input", "cache_write", "cache_read"))
    without_cache = (prompt_tokens * saved["LLM_PRICE_INPUT"]
                     + tokens["output"]["tokens"] * saved["LLM_PRICE_OUTPUT"]) / 1_000_000
    actual = sum(t["cost"] for t in tokens.values())
    saved_usd = without_cache - actual
    cache = {
        "without_cache": without_cache,
        "saved": saved_usd,
        "saved_percent": 100 * saved_usd / without_cache if without_cache > 0 else 0.0,
    }

    def grouped(column: str, key: str) -> list[dict]:
        """calls and cost per value of `column`, most expensive first (ties: by name, NULL first)."""
        rows = conn.execute(
            f"SELECT {column} AS value, COUNT(*) AS calls, COALESCE(SUM(cost_usd), 0.0) AS cost "
            f"FROM llm_calls WHERE tick <= ? GROUP BY {column} ORDER BY cost DESC, {column}",
            (tick,),
        )
        return [{key: r["value"], "calls": r["calls"], "cost": float(r["cost"])} for r in rows]

    # --- sessions: main.py doesn't record when it starts, so a long pause between two saved
    # ticks is taken as a restart. unixepoch() turns "2026-12-16 17:49:02" into whole seconds;
    # LAG(...) OVER (ORDER BY tick) is the value of the row before, in tick order (NULL for the first).
    # The first tick always starts a session (its gap is NULL).
    starts = conn.execute(
        "SELECT tick, sim_time, saved_at FROM ("
        "  SELECT tick, sim_time, saved_at,"
        "         unixepoch(saved_at) - unixepoch(LAG(saved_at) OVER (ORDER BY tick)) AS gap"
        "  FROM world_state WHERE tick <= ?"
        ") WHERE gap IS NULL OR gap > ? ORDER BY tick",
        (tick, RUNNING_SECONDS),
    ).fetchall()
    start = starts[-1]
    # A restarted main.py loads snapshot N and runs step N, so its first calls are tagged N and its
    # first snapshot is N + 1 = start_tick: the session's calls begin one tick before start_tick.
    # (Calls of a step the old main.py began but never saved are also tagged N and can't be told apart.)
    session_cost = cost_where("tick >= ?", start["tick"] - 1)

    # --- projection: the same last tick as run_status ---
    total_ticks = -(-saved["SIM_DAYS"] * SECONDS_PER_DAY // saved["TICK_SECONDS"])   # rounded up

    def limit(name: str) -> float:
        return saved.get(name, getattr(settings, name))      # the run's own, else today's settings.py

    return {
        "tick": tick,
        # the last finished step: calls tagged T happen during the step AFTER snapshot T (see sim/db.py),
        # so the step that led to snapshot T is the one tagged T - 1. At tick 0 there is none: tick -1
        # matches no row, so it is 0.
        "last_step": cost_where("tick = ?", tick - 1),
        "run": run_cost,
        "session": {
            "start_tick": start["tick"],
            "start_sim_time": start["sim_time"],
            "start_saved_at": start["saved_at"],
            "cost": session_cost,
            "sessions": len(starts),            # how many times main.py was started so far
        },
        "tokens": tokens,
        "cache": cache,
        "by_purpose": grouped("purpose", "purpose"),
        "by_agent": grouped("agent", "agent"),
        "per_hour": [{"tick": h["tick"], "sim_time": h["sim_time"], "cost": h["cost_usd"]}
                     for h in _hours(conn, tick)],
        "projection": {
            "total_ticks": total_ticks,
            "ticks_done": tick,
            # the run's cost so far, spread over the ticks done, times all ticks; None at tick 0
            "estimate": run_cost / tick * total_ticks if tick > 0 else None,
            "estimate_basis": "at the average rate so far",
            "warning_usd": limit("COST_WARNING_USD"),
            "stop_usd": limit("COST_STOP_USD"),
            "budget_usd": limit("COST_BUDGET_USD"),
        },
    }


# --- the Errors tab ---

# what _error_counts adds up per agent; the rows show them as count / of pairs (see _error_row)
_ERROR_COUNTS = ("invalid", "model_decisions", "fallbacks", "decisions", "impossible", "choices", "cancelled")


def _error_counts(conn: sqlite3.Connection, names: list[str], first: int, end: int) -> dict[str, dict]:
    """The error counts of every agent in `names` over the finished steps first <= tick < end.
    Three queries, all with SQL only (no prompt or response is read):
    - invalid: steps where a decision's first answer was rejected and the agent was asked again, one per
      agent and step (the first decide-retry row), as "invalid_answer" in logs(). model_decisions: the
      decisions the model made, decided_by "ai" or "fallback".
    - fallbacks / decisions: as metrics/errors.py fallbacks (every decision, ai, rules or fallback).
    - impossible / choices and cancelled: as metrics/errors.py impossible_choices and abandoned_actions,
      over the events whose step's decision was not a fallback (found by tick and agent, the same join
      as errors._agent_events). The actions are narrowed to the window first, so a short window stays cheap.
    An agent not in the agents table (never in a real run) is left out."""
    counts = {name: dict.fromkeys(_ERROR_COUNTS, 0) for name in names}
    queries = [
        "SELECT agent, COUNT(DISTINCT tick) AS invalid FROM llm_calls "
        "WHERE purpose = 'decide-retry' AND tick >= ? AND tick < ? GROUP BY agent",

        "SELECT agent, COUNT(*) AS decisions, SUM(decided_by = 'fallback') AS fallbacks, "
        "       SUM(decided_by IN ('ai', 'fallback')) AS model_decisions "
        "FROM actions WHERE tick >= ? AND tick < ? GROUP BY agent",

        "SELECT e.agent, SUM(e.kind IN ('started', 'impossible')) AS choices, "
        "       SUM(e.kind = 'impossible') AS impossible, "
        "       SUM(e.kind = 'cancelled' AND e.detail LIKE '%chose%') AS cancelled "
        "FROM events e "
        "JOIN (SELECT tick, agent FROM actions "
        "      WHERE tick >= ?1 AND tick < ?2 AND decided_by != 'fallback') a "
        "  ON a.tick = e.tick AND a.agent = e.agent "
        "WHERE e.tick >= ?1 AND e.tick < ?2 AND e.kind IN ('started', 'impossible', 'cancelled') "
        "GROUP BY e.agent",
    ]
    for query in queries:
        for r in conn.execute(query, (first, end)):
            if r["agent"] in counts:
                for key in r.keys()[1:]:                    # every column after the agent
                    counts[r["agent"]][key] += r[key] or 0  # SUM over no rows is NULL
    return counts


def _counted(count: int, of: int) -> dict:
    """A count and what it is a share of. share None = nothing to divide by. share_text is formatted
    here, by Python, so it rounds like the Metrics page (6.25% -> "6.2%"; JavaScript's toFixed gives 6.3)."""
    share = count / of if of else None
    return {"count": count, "of": of, "share": share,
            "share_text": "-" if share is None else f"{share:.1%}"}


def _error_row(agent: str, c: dict, family: bool = False) -> dict:
    return {
        "agent": agent,
        "family": family,
        "invalid": _counted(c["invalid"], c["model_decisions"]),
        "fallbacks": _counted(c["fallbacks"], c["decisions"]),
        "impossible": _counted(c["impossible"], c["choices"]),
        "cancelled": {"count": c["cancelled"]},             # a count only
    }


def _error_rows(counts: dict[str, dict]) -> list[dict]:
    """One row per agent, in the agents table's order, then the family: the sum of all of them."""
    family = {key: sum(c[key] for c in counts.values()) for key in _ERROR_COUNTS}
    return [_error_row(name, c) for name, c in counts.items()] + [_error_row("family", family, family=True)]


def errors(conn: sqlite3.Connection, tick: int) -> dict | None:
    """The live error counters of the Errors tab at snapshot `tick`: the last village hour and the whole
    run. None if `tick` isn't saved. Only finished steps count: rows tagged < tick (the rows tagged
    `tick` belong to the step after snapshot `tick`, see sim/db.py). The hour is the last
    3600 / TICK_SECONDS steps, with the run's own TICK_SECONDS; early in a run, the steps there are.
    In the hour, an agent already dead at its first snapshot gets "dead": true (the page shows "dead");
    one who died during the hour shows its counts. The whole run always has the counts, so for the
    fallbacks, impossible and cancelled columns they equal the sum of the days on the Metrics page."""
    if conn.execute("SELECT 1 FROM world_state WHERE tick = ?", (tick,)).fetchone() is None:
        return None
    saved = _run_settings(conn)
    per_hour = 3600 // saved.get("TICK_SECONDS", settings.TICK_SECONDS)
    first = max(0, tick - per_hour)
    names = [r["name"] for r in conn.execute("SELECT name FROM agents ORDER BY rowid")]

    # who was dead at the window's first snapshot (none if that snapshot is missing)
    dead = {r["agent"] for r in conn.execute(
        "SELECT agent FROM agent_state WHERE tick = ? AND dead = 1", (first,))}
    hour_rows = _error_rows(_error_counts(conn, names, first, tick))
    for row in hour_rows:
        row["dead"] = row["agent"] in dead and not row["family"]
    first_time = conn.execute("SELECT sim_time FROM world_state WHERE tick = ?", (first,)).fetchone()

    return {
        "tick": tick,
        "hour": {
            "first_tick": first,
            "first_sim_time": first_time["sim_time"] if first_time else None,
            "steps": tick - first,                          # 0 at tick 0, fewer than an hour early on
            "rows": hour_rows,
        },
        "run": {
            "steps": tick,
            "rows": _error_rows(_error_counts(conn, names, 0, tick)),
        },
    }


# --- the Notes tab ---

def memory(conn: sqlite3.Connection, tick: int, agent: str, limit: int = 500) -> dict | None:
    """One agent's memory up to and including `tick`: its newest midnight summary, the notebook as
    its prompt shows it, and all its notes (newest first, at most `limit`). None if `tick` isn't saved."""
    if conn.execute("SELECT 1 FROM world_state WHERE tick = ?", (tick,)).fetchone() is None:
        return None
    saved = _run_settings(conn)

    def setting(name: str) -> int:
        return saved.get(name, getattr(settings, name))      # the run's own, else today's settings.py

    # every note query: the agent's notes up to `tick`, with the village time of their tick
    select = ("SELECT n.id, n.tick, w.sim_time, n.text, n.important FROM notes n "
              "LEFT JOIN world_state w ON w.tick = n.tick WHERE n.agent = ? AND n.tick <= ?")

    def note(r: sqlite3.Row) -> dict:
        return {"id": r["id"], "tick": r["tick"], "sim_time": r["sim_time"],
                "text": r["text"], "important": bool(r["important"])}

    # The notebook: the same rule as db.notebook() (what sim/situation.py puts in the prompt), but
    # only with notes up to `tick`: the newest NOTES_RECENT notes, plus up to NOTES_IMPORTANT
    # important notes older than those (the newest of them); then all of it oldest first.
    recent = conn.execute(select + " ORDER BY n.id DESC LIMIT ?",
                          (agent, tick, setting("NOTES_RECENT"))).fetchall()
    oldest_recent = recent[-1]["id"] if recent else 0          # no notes: no older important ones either
    older_important = conn.execute(
        select + " AND n.important = 1 AND n.id < ? ORDER BY n.id DESC LIMIT ?",
        (agent, tick, oldest_recent, setting("NOTES_IMPORTANT")),
    ).fetchall()
    rows = recent + older_important                            # newest first, all the way down
    rows.reverse()                                             # ...turned around: oldest first
    notebook = [dict(note(r), in_notebook=True) for r in rows]
    in_notebook = {n["id"] for n in notebook}                  # a set: fast "is this id in it?"

    notes = [dict(note(r), in_notebook=r["id"] in in_notebook)
             for r in conn.execute(select + " ORDER BY n.id DESC LIMIT ?", (agent, tick, limit))]
    total = conn.execute("SELECT COUNT(*) FROM notes WHERE agent = ? AND tick <= ?",
                         (agent, tick)).fetchone()[0]

    # the newest midnight summary up to `tick` (memories.tick is the midnight tick it was written at)
    row = conn.execute(
        "SELECT m.tick, w.sim_time, m.text FROM memories m LEFT JOIN world_state w ON w.tick = m.tick "
        "WHERE m.agent = ? AND m.kind = 'summary' AND m.tick <= ? ORDER BY m.tick DESC, m.id DESC LIMIT 1",
        (agent, tick),
    ).fetchone()
    summary = None if row is None else {"tick": row["tick"], "sim_time": row["sim_time"], "text": row["text"]}

    return {
        "tick": tick,
        "agent": agent,
        "summary": summary,
        "notebook": notebook,
        "notes": notes,
        "total_notes": total,
    }


# --- the Agent review page ---

REVIEW_NEEDS = ("hunger", "energy", "social")
_ONE = {"berries": "berry", "vegetables": "vegetable", "seeds": "seed"}     # wood stays wood
# finished actions that join into one line while nothing else happens in between: what was done
_REVIEW_JOINED = {"eat": "ate", "pick": "picked", "chop": "chopped"}


def _items(n: int, item: str) -> str:
    """(1, "berries") -> "1 berry", (3, "berries") -> "3 berries"."""
    return f"{n} {_ONE.get(item, item) if n == 1 else item}"


def _reached(before: float, after: float) -> tuple[str, int] | None:
    """The whole number a need reached between two snapshots: 7.99 -> 8.0 is ("up", 8), 5.01 -> 5.0 is
    ("down", 5). None if it didn't reach one."""
    if after > before and math.floor(after) > math.floor(before):
        return "up", math.floor(after)
    if after < before and math.ceil(after) < math.ceil(before):
        return "down", math.ceil(after)
    return None


def _finished_text(event: sqlite3.Row, target: str | None, own: dict[str, int], before: sqlite3.Row,
                   after: sqlite3.Row, fire_was_burning: bool) -> tuple[str, bool, str | None, int] | None:
    """One finished action as (text, got nothing, item, how many); None = not shown (a walk, a talk
    that didn't raise social). own: how this step's own action changed what the agent carries."""
    action, detail = event["action"], event["detail"]

    def moved(done: str, failed: str, item: str, n: int, end: str = "") -> tuple[str, bool, str | None, int]:
        return (f"{done} {_items(n, item)}{end}", False, item, n) if n > 0 else (failed, True, None, 0)

    if action == "eat":
        # from the hands, or from storage: then only the hunger shows it. At hunger 0 it can't show.
        ate = own.get(target, 0) < 0 or after["hunger"] < before["hunger"] or before["hunger"] < 0.01
        return moved("ate", f"wanted to eat {target}, but they were gone", target, int(ate))
    if action == "pick":
        return moved("picked", "picked, but got nothing", "berries", own.get("berries", 0))
    if action == "chop":
        return moved("chopped", "chopped, but couldn't carry the wood", "wood", own.get("wood", 0))
    if action == "store":
        return moved("put", f"wanted to store {target}, but had none left", target, -own.get(target, 0),
                     " into storage")
    if action == "take":
        return moved("took", f"wanted {target} from storage, but got nothing", target, own.get(target, 0),
                     " from storage")
    if action == "plant":
        return moved("planted", "planted nothing: no plot or seed left", "seeds", -own.get("seeds", 0))
    if action == "harvest":
        got = [_items(n, item) for item, n in own.items() if n > 0]
        return ("harvested " + " and ".join(got), False, None, 0) if got else \
               ("harvested, but got nothing", True, None, 0)
    if action == "add_wood":
        return moved("put", "put no wood on the hearth", "wood", -own.get("wood", 0), " on the hearth")
    if action == "light":
        return ("wanted to light the fire, but it was already burning", True, None, 0) if fire_was_burning \
            else ("lit the fire", False, None, 0)
    if action == "give":                                    # "2 berries to Mia" or "nothing given, Mia left"
        n, _, rest = detail.partition(" ")
        if not n.isdigit():
            return f"wanted to give {target}: {detail}", True, None, 0
        item, _, who = rest.partition(" ")
        return f"gave {_items(int(n), item)} {who}", False, None, 0
    if action == "talk":                                    # talk_outcome(): "with ..." = social went up
        return (f"talked {detail}", False, None, 0) if detail.startswith("with ") else None
    if action in ("rest", "sleep", "wake"):
        return {"rest": "rested", "sleep": "fell asleep", "wake": "woke up"}[action], False, None, 0
    return None                                             # go


def _review_steps(states: list[sqlite3.Row], events: dict[int, list[sqlite3.Row]], times: dict[int, str],
                  burning: dict[int, bool], chosen: dict[int, str | None]) -> tuple[list[dict], dict]:
    """One agent's lines, oldest first, and the last change of each need. states: its snapshots."""
    entries: list[dict] = []
    last: dict[str, dict | None] = dict.fromkeys(REVIEW_NEEDS)

    for before, after in zip(states, states[1:]):           # like for (i = 1; ...) with states[i-1], states[i]
        time = times[after["tick"]]                         # a step's result is first seen in the next snapshot
        found = events.get(before["tick"], [])
        # which need this step's own action moves: eating hunger, resting energy, a real talk social
        by_action = {}
        for e in found:
            if e["kind"] == "finished":
                need = {"eat": "hunger", "rest": "energy", "talk": "social"}.get(e["action"])
                if need and (e["action"] != "talk" or e["detail"].startswith("with ")):
                    by_action[need] = e["id"]

        for need in REVIEW_NEEDS:
            reached = None if need in by_action else _reached(before[need], after[need])
            if reached is not None:
                way, number = reached
                last[need] = {"sim_time": time, "way": way, "to": number}
                entries.append({"kind": "need", "sim_time": time, "first_time": time, "nothing": False,
                                "text": f"{need} {way} to {number}", "change": None})

        if not found:
            continue
        # what this step's own action moved: the change in the hands, without what others gave
        held, holds = json.loads(before["carrying"]), json.loads(after["carrying"])
        own = {item: holds.get(item, 0) - held.get(item, 0) for item in holds.keys() | held.keys()}
        for e in found:
            if e["kind"] == "received":                     # "2 berries from Leo"
                n, item, _ = e["detail"].split(" ", 2)
                own[item] = own.get(item, 0) - int(n)

        for e in found:
            action, item, n = e["action"], None, 0
            if e["kind"] == "received":
                amount, thing, who = e["detail"].split(" ", 2)
                text, nothing = f"got {_items(int(amount), thing)} {who}", False
            elif e["kind"] == "collapsed":
                text, nothing = "collapsed: no energy left, fell asleep", False
            elif e["kind"] == "died":
                text, nothing = "died of hunger", False
            elif e["kind"] == "impossible":                 # only read for a dead agent
                text, nothing = f"tried to {action.replace('_', ' ')}: {e['detail']}", True
            else:
                # the target: in the snapshot before, or (started and finished in one step) in the decision
                target = before["current_target"] if before["current_action"] == action \
                    else chosen.get(before["tick"])
                shown = _finished_text(e, target, own, before, after, burning[before["tick"]])
                if shown is None:
                    continue
                text, nothing, item, n = shown

            change = None
            for need, event_id in by_action.items():
                if event_id == e["id"] and not nothing:
                    change = {"need": need, "before": before[need], "after": after[need]}
                    if after[need] != before[need]:
                        last[need] = {"sim_time": time, "way": "up" if after[need] > before[need] else "down",
                                      "to": after[need]}
            entry = {"kind": "nothing" if nothing else e["kind"], "sim_time": time, "first_time": time,
                     "nothing": nothing, "text": text, "change": change, "_join": None}
            if action in _REVIEW_JOINED and n > 0:
                entry["_join"] = (action, item)
                entry["_n"] = n
                previous = entries[-1] if entries else None
                if previous is not None and previous.get("_join") == entry["_join"]:
                    entries.pop()                           # one line for both: from the first to this one
                    entry["_n"] += previous["_n"]
                    entry["first_time"] = previous["first_time"]
                    entry["text"] = f"{_REVIEW_JOINED[action]} {_items(entry['_n'], item)}"
                    if change is not None:
                        change["before"] = previous["change"]["before"]
            if e["kind"] == "impossible":                   # the same try again and again: one line
                entry["_join"], entry["_n"] = ("impossible", text), 1
                previous = entries[-1] if entries else None
                if previous is not None and previous.get("_join") == entry["_join"]:
                    entries.pop()
                    entry["_n"] += previous["_n"]
                    entry["first_time"] = previous["first_time"]
                    entry["text"] = f"{text} ({entry['_n']} times)"
            entries.append(entry)

    for entry in entries:                                   # the helper keys stay here
        entry.pop("_join", None)
        entry.pop("_n", None)
    return entries, last


def _review_rows(conn: sqlite3.Connection, agent: str, first: int, end: int, impossible: bool) -> tuple:
    """What _review_steps needs about one agent, from snapshot `first` to snapshot `end`: its snapshots,
    events per tick, village times, whether the fire burned, and the targets it chose.
    impossible: also the actions it chose that weren't possible."""
    window = (first, end)
    states = conn.execute(
        "SELECT tick, hunger, energy, social, carrying, current_action, current_target FROM agent_state "
        "WHERE tick >= ? AND tick <= ? AND agent = ? ORDER BY tick", (*window, agent)).fetchall()
    events: dict[int, list] = {}
    for r in conn.execute("SELECT id, tick, kind, action, detail FROM events "
                          "WHERE tick >= ? AND tick < ? AND agent = ? "
                          "AND (kind IN ('finished', 'received', 'collapsed', 'died') OR (? AND kind = 'impossible')) "
                          "ORDER BY id", (*window, agent, impossible)):
        events.setdefault(r["tick"], []).append(r)          # like Java's computeIfAbsent
    times, burning = {}, {}
    for r in conn.execute("SELECT tick, sim_time, hearth_burning FROM world_state "
                          "WHERE tick >= ? AND tick <= ?", window):
        times[r["tick"]] = r["sim_time"]
        burning[r["tick"]] = bool(r["hearth_burning"])
    chosen = {r["tick"]: r["target"] for r in conn.execute(
        "SELECT tick, target FROM actions WHERE tick >= ? AND tick < ? AND agent = ? AND action != ?",
        (*window, agent, CONTINUE))}
    return states, events, times, burning, chosen


def review(conn: sqlite3.Connection, tick: int, hours: int = 3) -> dict | None:
    """The Agent review page: for every agent its state at `tick`, and what changed its numbers or its
    food in the `hours` village hours before it, newest first. None if `tick` isn't saved.
    For a dead agent: the hours before its death, however long ago it died ("died" says when),
    with the impossible actions it tried too.
    Lines: a need reaching a whole number by itself, finished actions (without walks, and talks that
    didn't raise social), things received, collapsing, dying. No speech, reasons or notes.
    Only finished steps count: rows tagged < tick (see sim/db.py)."""
    now = conn.execute("SELECT sim_time, day FROM world_state WHERE tick = ?", (tick,)).fetchone()
    if now is None:
        return None
    saved = _run_settings(conn)
    step_seconds = saved.get("TICK_SECONDS", settings.TICK_SECONDS)
    starve_seconds = saved.get("STARVE_SECONDS", settings.STARVE_SECONDS)
    window = hours * 3600 // step_seconds
    # a dead agent's hours end at its first dead snapshot, one after the step with the "died" event
    died = {r["agent"]: r["tick"] + 1 for r in conn.execute(
        "SELECT agent, tick FROM events WHERE kind = 'died' AND tick < ?", (tick,))}

    agents = []
    for a in _agents_at(conn, tick, _places(conn)):
        name = a["name"]
        end = died.get(name, tick)
        first = max(0, end - window)
        rows, *rest = _review_rows(conn, name, first, end, impossible=name in died)
        entries, last = _review_steps(rows, *rest)
        entries.reverse()
        starving = None
        if a["starving"] > 0 and not a["dead"]:             # hunger is at 10: since when, and until when
            moment = datetime.strptime(now["sim_time"], TIME_FORMAT)
            starving = {
                # the step that reached 10 already counted, so the first snapshot at 10 is one step later
                "since": (moment - timedelta(seconds=a["starving"] - step_seconds)).strftime(TIME_FORMAT),
                "dies_at": (moment + timedelta(seconds=starve_seconds - a["starving"])).strftime(TIME_FORMAT),
            }
        agents.append({
            "name": name, "age": a["age"], "place": a["place"], "asleep": a["asleep"], "dead": a["dead"],
            "action": a["action"], "carrying": a["carrying"], "starving": starving,
            "needs": {need: {"value": a[need], "start": rows[0][need], "last": last[need]}
                      for need in REVIEW_NEEDS},
            "entries": entries,
            "first_sim_time": rest[1][first],
            "full": end - first == window,                  # False: the run is younger than that
            "died": None if name not in died else dict(conn.execute(
                "SELECT sim_time, day FROM world_state WHERE tick = ?", (end,)).fetchone()),
        })
    return {"tick": tick, "sim_time": now["sim_time"], "day": now["day"], "hours": hours, "agents": agents}


if __name__ == "__main__":
    # In-memory database: free, fast, no API calls.
    from sim import db, settings
    from sim.action import Action
    from sim.world import create_world
    settings.HUNGER_SECONDS_AWAKE, settings.HUNGER_SECONDS_ASLEEP = 60 * 60, 3 * 60 * 60   # the numbers below assume it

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
    assert shown["Ben"]["action"] == {"name": "go", "target": "forest", "amount": 1, "to": None,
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
                       "action": "eat", "target": None, "amount": 1, "to": None, "decided_by": "ai",
                       "reason": "hungry"}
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

    # --- costs: per_hour is exactly the logs' hour lines (same 250-tick run) ---
    for t in (250, 244, 131, 0):
        assert costs(conn, t)["per_hour"] == [
            {"tick": e["tick"], "sim_time": e["sim_time"], "cost": e["cost_usd"]}
            for e in logs(conn, t) if e["kind"] == "hour"]
    assert [h["tick"] for h in costs(conn, 250)["per_hour"]] == [0, 120, 240]

    # ===== costs: a run of 10 ticks with hand-made calls and two restarts =====
    conn = db.connect(":memory:")
    world = create_world()
    db.start_run(conn, world, name="costs", brain="ai")
    for _ in range(10):
        world.clock.advance()
        db.save_tick(conn, world, [], [])

    # real save times: 30 s apart, then gaps. 3 -> 4: 230 s (a restart), 5 -> 6: exactly 120 s (not one:
    # "more than"), 7 -> 8: 530 s (a restart). So main.py was started at ticks 0, 4 and 8.
    base = datetime(2026, 12, 16, 10, 0, 0)
    for t in range(11):
        extra = (200 if t >= 4 else 0) + (90 if t >= 6 else 0) + (500 if t >= 8 else 0)
        with conn:
            conn.execute("UPDATE world_state SET saved_at = ? WHERE tick = ?",
                         ((base + timedelta(seconds=30 * t + extra)).strftime(TIME_FORMAT), t))

    def price(inp, write, read, out):
        """What llm.cost() would store, with today's prices (= the run's own, saved at start_run)."""
        return (inp * settings.LLM_PRICE_INPUT + write * settings.LLM_PRICE_CACHE_WRITE
                + read * settings.LLM_PRICE_CACHE_READ + out * settings.LLM_PRICE_OUTPUT) / 1_000_000

    # (tick, agent, purpose, input, cache_write, cache_read, output, error); tokens None = a failed call
    calls = [
        (0, "Ana", "decide", 1000, 2000, 0, 100, None),
        (1, "Ben", "decide", 500, 0, 10000, 50, None),
        (3, None, "summary", 2000, 0, 0, 400, None),            # no agent
        (3, "Ana", "decide", None, None, None, None, "RateLimitError: slow"),   # failed: tokens NULL
        (4, "Ana", "decide-retry", 100, 0, 5000, 20, None),
        (7, "Mia", "decide", 300, 0, 8000, 30, None),
        (9, "Ben", "decide", 200, 0, 9000, 60, None),
        (10, "Vera", "decide", 400, 300, 7000, 80, None),
        (None, "Ana", "interview", 99999, 0, 0, 9999, None),    # tick NULL: never counts
    ]
    with conn:
        for t, agent, purpose, inp, write, read, out, error in calls:
            cost = None if inp is None else price(inp, write, read, out)
            conn.execute(
                "INSERT INTO llm_calls (tick, agent, purpose, prompt, system_prompt, input_tokens, "
                "cache_write_tokens, cache_read_tokens, output_tokens, cost_usd, error) "
                "VALUES (?, ?, ?, '', '', ?, ?, ?, ?, ?, ?)",
                (t, agent, purpose, inp, write, read, out, cost, error))

    def expected_cost(first, last):
        """The cost of the hand-made calls with first <= tick <= last."""
        return sum(price(i, w, r, o) for t, _, _, i, w, r, o, _ in calls
                   if t is not None and i is not None and first <= t <= last)

    assert costs(conn, 11) is None and costs(conn, -1) is None
    c = costs(conn, 10)
    assert list(c) == ["tick", "last_step", "run", "session", "tokens", "cache",
                       "by_purpose", "by_agent", "per_hour", "projection"]
    assert c["tick"] == 10
    assert math.isclose(c["last_step"], price(200, 0, 9000, 60))         # the calls tagged 9, not 10
    assert math.isclose(c["run"], expected_cost(0, 10))
    assert math.isclose(c["run"], state_at(conn, 10)["cost_usd"])       # the header shows the same

    # sessions: started at 0, 4 and 8. The session from 8 owns the calls from tick 7 on (its first step)
    s = c["session"]
    assert s["sessions"] == 3 and s["start_tick"] == 8
    assert s["start_sim_time"] == conn.execute("SELECT sim_time FROM world_state WHERE tick = 8").fetchone()[0]
    assert s["start_saved_at"] == (base + timedelta(seconds=30 * 8 + 790)).strftime(TIME_FORMAT)
    assert math.isclose(s["cost"], expected_cost(7, 10))
    # the tick cutoff: only ticks <= `tick` are looked at
    s7 = costs(conn, 7)["session"]
    assert (s7["sessions"], s7["start_tick"]) == (2, 4) and math.isclose(s7["cost"], expected_cost(3, 7))
    s3 = costs(conn, 3)["session"]
    assert (s3["sessions"], s3["start_tick"]) == (1, 0) and math.isclose(s3["cost"], expected_cost(0, 3))
    assert costs(conn, 5)["session"]["sessions"] == 2 and costs(conn, 6)["session"]["start_tick"] == 4

    # tokens: sums (the failed call's NULLs count 0, the tick NULL row not at all) and their cost
    sums = {"input": 4500, "cache_write": 2300, "cache_read": 39000, "output": 740}
    prices = {"input": settings.LLM_PRICE_INPUT, "cache_write": settings.LLM_PRICE_CACHE_WRITE,
              "cache_read": settings.LLM_PRICE_CACHE_READ, "output": settings.LLM_PRICE_OUTPUT}
    assert list(c["tokens"]) == ["input", "cache_write", "cache_read", "output"]
    for name, total in sums.items():
        assert c["tokens"][name]["tokens"] == total
        assert math.isclose(c["tokens"][name]["cost"], total * prices[name] / 1_000_000)
    assert math.isclose(sum(t["cost"] for t in c["tokens"].values()), c["run"])   # nothing missing

    # cache: every prompt token at the input price, minus what it really cost
    without = ((4500 + 2300 + 39000) * settings.LLM_PRICE_INPUT + 740 * settings.LLM_PRICE_OUTPUT) / 1e6
    assert math.isclose(c["cache"]["without_cache"], without)
    assert math.isclose(c["cache"]["saved"], without - c["run"])
    assert math.isclose(c["cache"]["saved_percent"], 100 * (without - c["run"]) / without)
    assert c["cache"]["saved"] > 0

    # by purpose and by agent: most expensive first; failed calls count as calls, cost 0
    def check_groups(groups, key, index):
        totals = {}
        for row in calls:
            if row[0] is None:
                continue
            value = row[index]
            n, cost = totals.get(value, (0, 0.0))
            totals[value] = (n + 1, cost + (0.0 if row[3] is None else price(*row[3:7])))
        assert [g[key] for g in groups] == sorted(totals, key=lambda v: -totals[v][1])
        for g in groups:
            assert g["calls"] == totals[g[key]][0] and math.isclose(g["cost"], totals[g[key]][1])
        costs_in_order = [g["cost"] for g in groups]
        assert costs_in_order == sorted(costs_in_order, reverse=True)

    check_groups(c["by_purpose"], "purpose", 2)
    check_groups(c["by_agent"], "agent", 1)
    no_agent = [g for g in c["by_agent"] if g["agent"] is None]          # the summary without an agent
    assert len(no_agent) == 1 and no_agent[0]["calls"] == 1
    assert math.isclose(no_agent[0]["cost"], price(2000, 0, 0, 400))
    assert "interview" not in [g["purpose"] for g in c["by_purpose"]]    # tick NULL
    assert [g["calls"] for g in c["by_agent"] if g["agent"] == "Ana"] == [3]   # incl. the failed one

    # per hour: 10 ticks are all in the first village hour
    assert len(c["per_hour"]) == 1 and c["per_hour"][0]["tick"] == 0
    assert math.isclose(c["per_hour"][0]["cost"], c["run"])

    # projection: the run's cost per tick so far times every tick of the run
    total = -(-settings.SIM_DAYS * SECONDS_PER_DAY // settings.TICK_SECONDS)
    p = c["projection"]
    assert p["total_ticks"] == total and p["ticks_done"] == 10
    assert math.isclose(p["estimate"], c["run"] / 10 * total)
    assert (p["warning_usd"], p["stop_usd"], p["budget_usd"]) == (
        settings.COST_WARNING_USD, settings.COST_STOP_USD, settings.COST_BUDGET_USD)

    # tick 0: no step finished yet; the run already holds the first call; no rate yet, so no estimate
    c0 = costs(conn, 0)
    assert c0["last_step"] == 0.0 and math.isclose(c0["run"], price(1000, 2000, 0, 100))
    assert c0["projection"]["estimate"] is None
    assert math.isclose(costs(conn, 1)["last_step"], price(1000, 2000, 0, 100))    # the tick-0 calls
    assert math.isclose(costs(conn, 4)["last_step"], price(2000, 0, 0, 400))      # tick 3: the failed one costs 0
    assert costs(conn, 3)["last_step"] == 0.0                         # no calls at tick 2

    # the run's own settings win: other prices, days and limits there change the answer...
    with conn:
        conn.execute("UPDATE run_info SET settings = json_set(settings, '$.LLM_PRICE_INPUT', 1.0, "
                     "'$.LLM_PRICE_OUTPUT', 2.0, '$.SIM_DAYS', 2, '$.COST_WARNING_USD', 7)")
    c2 = costs(conn, 10)
    assert math.isclose(c2["tokens"]["input"]["cost"], 4500 * 1.0 / 1e6)
    assert math.isclose(c2["tokens"]["output"]["cost"], 740 * 2.0 / 1e6)
    assert math.isclose(c2["tokens"]["cache_read"]["cost"], c["tokens"]["cache_read"]["cost"])
    assert math.isclose(c2["cache"]["without_cache"], ((4500 + 2300 + 39000) * 1.0 + 740 * 2.0) / 1e6)
    assert math.isclose(c2["run"], c["run"])          # stored costs don't change with the prices
    assert c2["projection"]["total_ticks"] == 2 * SECONDS_PER_DAY // settings.TICK_SECONDS
    assert c2["projection"]["warning_usd"] == 7
    # ...and a limit missing there (an older run) comes from sim/settings.py
    with conn:
        conn.execute("UPDATE run_info SET settings = json_remove(settings, '$.COST_WARNING_USD', "
                     "'$.COST_STOP_USD', '$.COST_BUDGET_USD')")
    p = costs(conn, 10)["projection"]
    assert (p["warning_usd"], p["stop_usd"], p["budget_usd"]) == (
        settings.COST_WARNING_USD, settings.COST_STOP_USD, settings.COST_BUDGET_USD)

    assert json.loads(json.dumps(c)) == c and json.loads(json.dumps(c0)) == c0
    print("costs tests passed")

    # ===== memory: notes and summaries of 80 steps =====
    conn = db.connect(":memory:")
    world = create_world()
    db.start_run(conn, world, name="memory", brain="ai")
    assert settings.NOTES_RECENT == 10 and settings.NOTES_IMPORTANT == 10, "the ticks below assume 10 and 10"

    def note_by(tick, agent, text, important=False):
        return Decision(tick, agent, Action("rest"), decided_by="ai", remember=text, important=important)

    # what happens during step t (saved with snapshot t + 1, tagged t)
    for t in range(80):
        decisions, summaries = [], []
        if 10 <= t < 50:                              # Vera: 40 notes, every 2nd one important
            decisions.append(note_by(t, "Vera", f"vera {t}", important=t % 2 == 0))
        if t == 55:                                   # Mia: an old ordinary and an old important note...
            decisions += [note_by(t, "Mia", "plain old note"), note_by(t, "Mia", "keep this", True)]
        if 56 <= t < 76:                              # ...then 20 newer ordinary ones
            decisions.append(note_by(t, "Mia", f"mia {t}"))
        if t in (5, 6):
            decisions.append(note_by(t, "Ben", f"ben {t}", important=True))
        if t == 1:
            decisions.append(note_by(t, "Ana", "ana's only note"))
        if t == 20:                                   # two "midnights" for Ana, one for Ben
            summaries = [("Ana", "Ana's first summary"), ("Ben", "Ben's summary")]
        if t == 60:
            summaries = [("Ana", "Ana's second summary")]
        world.clock.advance()
        db.save_tick(conn, world, decisions, [], [], summaries)
    assert latest_tick(conn) == 80

    def ticks_of(notes):
        return [n["tick"] for n in notes]

    # the newest tick: the same notes as the real db.notebook, in the same order
    for name in ["Ana", "Ben", "Vera", "Leo", "Mia"]:
        m = memory(conn, 80, name)
        assert [(n["tick"], n["text"], n["important"]) for n in m["notebook"]] == db.notebook(conn, name), name
    vera = memory(conn, 80, "Vera")
    assert list(vera) == ["tick", "agent", "summary", "notebook", "notes", "total_notes"]
    assert vera["tick"] == 80 and vera["agent"] == "Vera"
    # the newest 10 (40..49), plus the newest 10 older important ones (20, 22, ..., 38), oldest first
    assert ticks_of(vera["notebook"]) == list(range(20, 40, 2)) + list(range(40, 50))
    assert vera["notebook"][0] == {"id": vera["notebook"][0]["id"], "tick": 20, "text": "vera 20",
                                   "sim_time": conn.execute("SELECT sim_time FROM world_state WHERE tick = 20"
                                                            ).fetchone()[0],
                                   "important": True, "in_notebook": True}

    # an older tick: the notebook as it was then (notes 10..30: recent 21..30, older important 10..20 even)
    assert ticks_of(memory(conn, 30, "Vera")["notebook"]) == [10, 12, 14, 16, 18, 20] + list(range(21, 31))
    assert ticks_of(memory(conn, 12, "Vera")["notebook"]) == [10, 11, 12]
    assert memory(conn, 9, "Vera")["notebook"] == [] and memory(conn, 9, "Vera")["total_notes"] == 0

    # Mia: the old important note stays while 20 newer ordinary ones push the rest out
    mia = memory(conn, 80, "Mia")
    assert mia["notebook"][0]["text"] == "keep this" and mia["notebook"][0]["important"] is True
    assert ticks_of(mia["notebook"][1:]) == list(range(66, 76))
    assert "plain old note" not in [n["text"] for n in mia["notebook"]]
    assert [n["text"] for n in memory(conn, 60, "Mia")["notebook"]][:2] == ["plain old note", "keep this"]

    # "notes": all of them, newest first; in_notebook right on every one
    for name, m in [("Mia", mia), ("Vera", vera)]:
        ids = [n["id"] for n in m["notes"]]
        assert ids == sorted(ids, reverse=True)
        book = {n["id"] for n in m["notebook"]}
        assert all(n["in_notebook"] == (n["id"] in book) for n in m["notes"]), name
        assert sum(n["in_notebook"] for n in m["notes"]) == len(m["notebook"])
    plain = next(n for n in mia["notes"] if n["text"] == "plain old note")
    keep = next(n for n in mia["notes"] if n["text"] == "keep this")
    assert plain["in_notebook"] is False and keep["in_notebook"] is True
    assert sum(not n["in_notebook"] for n in vera["notes"]) == 40 - 20    # 20 shown, 20 not

    # limit and total_notes
    assert vera["total_notes"] == 40 and len(vera["notes"]) == 40
    five = memory(conn, 80, "Vera", limit=5)
    assert ticks_of(five["notes"]) == [49, 48, 47, 46, 45] and five["total_notes"] == 40
    assert five["notebook"] == vera["notebook"]                            # the limit is only for "notes"
    assert memory(conn, 30, "Vera")["total_notes"] == 21                   # notes up to `tick` only

    # the summary: None before the first midnight, then the newest one up to `tick`
    assert memory(conn, 19, "Ana")["summary"] is None
    first = memory(conn, 20, "Ana")["summary"]
    assert first == {"tick": 20, "text": "Ana's first summary",
                     "sim_time": conn.execute("SELECT sim_time FROM world_state WHERE tick = 20").fetchone()[0]}
    assert memory(conn, 59, "Ana")["summary"] == first
    assert memory(conn, 60, "Ana")["summary"]["text"] == "Ana's second summary"
    assert memory(conn, 80, "Ana")["summary"]["text"] == "Ana's second summary"

    # another agent's notes and summaries never appear
    ana = memory(conn, 80, "Ana")
    assert [n["text"] for n in ana["notes"]] == ["ana's only note"] and ana["total_notes"] == 1
    assert memory(conn, 80, "Ben")["summary"]["text"] == "Ben's summary"
    assert memory(conn, 80, "Leo") == {"tick": 80, "agent": "Leo", "summary": None, "notebook": [],
                                       "notes": [], "total_notes": 0}
    assert memory(conn, 80, "Nobody")["notes"] == []
    assert memory(conn, 81, "Ana") is None and memory(conn, -1, "Ana") is None

    # the run's own NOTES_RECENT wins over sim/settings.py
    with conn:
        conn.execute("UPDATE run_info SET settings = json_set(settings, '$.NOTES_RECENT', 3)")
    # the newest 3 (47..49), plus the newest 10 older important ones (28, 30, ..., 46)
    assert ticks_of(memory(conn, 80, "Vera")["notebook"]) == list(range(28, 47, 2)) + [47, 48, 49]
    assert [n["tick"] for n in memory(conn, 80, "Mia")["notebook"]] == [55, 73, 74, 75]

    for value in (vera, five, ana, memory(conn, 19, "Ana")):
        assert json.loads(json.dumps(value)) == value
    print("memory tests passed")

    # ===== logs: run_log rows of a run that was stopped and continued three times =====
    conn = db.connect(":memory:")                      # call_row() and dec() above use this one now
    world = create_world()
    db.start_run(conn, world, name="run_log", brain="ai")
    db.add_run_log(conn, "interrupted", "tick 0, kept")                 # tick 0: shows at the very start

    def step(t, calls=(), decisions=()):
        """Step t: its model calls, then save_tick (snapshot t + 1)."""
        for agent, error in calls:
            call_row(t, agent, "decide", None if error else 0.1, error)
        world.clock.advance()
        db.save_tick(conn, world, list(decisions), [])

    # session 1: steps 0..9; step 9 has an API error and Ben's fallback. After snapshot 10: the warning
    # and the fallback stop (main.py logs both right after save_tick, so both get tick 10)
    for t in range(9):
        step(t)
    step(9, calls=[("Ben", "APIConnectionError"), ("Ben", None)], decisions=[dec(9, "Ben", "rest", by="fallback")])
    db.add_run_log(conn, "cost_warning", "over $10")
    db.add_run_log(conn, "fallback_stop", "Ben: 10 fallbacks")
    # session 2: step 10 is saved (snapshot 11); step 11 fails twice and the model is unavailable
    step(10, calls=[("Ben", "RateLimitError")], decisions=[dec(10, "Ben", "rest", by="fallback")])
    call_row(11, "Ana", "decide", None, "InternalServerError 1")
    call_row(11, "Ana", "decide", None, "InternalServerError 2")
    db.add_run_log(conn, "model_unavailable", "InternalServerError")    # tick 11
    # session 3: over the cost limit before the first tick: stops at once, also tick 11
    db.add_run_log(conn, "cost_stop", "over $20")
    # session 4 (the limit raised): step 11 is saved (snapshot 12); Ctrl+C during step 12
    step(11, calls=[("Ana", None)], decisions=[dec(11, "Ana", "eat")])
    call_row(12, "Mia", "decide", None, "APITimeoutError")
    db.add_run_log(conn, "interrupted", "Ctrl+C")                       # tick 12
    with conn:                                                          # tick NULL: never shown
        conn.execute("INSERT INTO run_log (tick, created_at, kind, detail) "
                     "VALUES (NULL, '2026-12-17 10:00:00', 'interrupted', 'no tick')")

    full = logs(conn, 12)
    assert [(e["kind"], e["tick"]) for e in full] == [
        ("hour", 0), ("interrupted", 0),
        ("api_error", 9), ("fallback", 9),
        # the snapshot's notices before the next step's calls, then that step's fallback
        ("cost_warning", 10), ("fallback_stop", 10), ("api_error", 10), ("fallback", 10),
        # cost_stop was logged after model_unavailable (a higher id), but it is about snapshot 11:
        # first; model_unavailable after the API errors that caused it
        ("cost_stop", 11), ("api_error", 11), ("api_error", 11), ("model_unavailable", 11),
        ("api_error", 12), ("interrupted", 12),
    ], [(e["kind"], e["tick"]) for e in full]
    stop = full[5]
    assert list(stop) == ["kind", "tick", "sim_time", "detail", "created_at"]
    assert stop["detail"] == "Ben: 10 fallbacks" and stop["sim_time"] == conn.execute(
        "SELECT sim_time FROM world_state WHERE tick = 10").fetchone()[0]
    assert abs((datetime.now() - datetime.strptime(stop["created_at"], TIME_FORMAT)).total_seconds()) < 5
    assert [e["error"] for e in full if e["kind"] == "api_error" and e["tick"] == 11] == [
        "InternalServerError 1", "InternalServerError 2"]                  # same group: by id
    assert "no tick" not in json.dumps(full)

    # an older tick: rows after it are left out
    assert [e["kind"] for e in logs(conn, 10)][-4:] == ["cost_warning", "fallback_stop", "api_error", "fallback"]
    assert [e["kind"] for e in logs(conn, 9)] == ["hour", "interrupted", "api_error", "fallback"]
    assert [e["kind"] for e in logs(conn, 0)] == ["hour", "interrupted"]
    assert logs(conn, 11)[1:] == full[1:-2]            # [0] is the hour line: it counts calls up to `tick`

    # a file made before run_log existed: the same log without those rows
    with conn:
        conn.execute("DROP TABLE run_log")
    run_log_kinds = set(db.RUN_LOG_KINDS)
    assert logs(conn, 12) == [e for e in full if e["kind"] not in run_log_kinds]
    assert json.loads(json.dumps(full)) == full
    print("run_log tests passed")

    # ===== give: `to` in the state and in Activity; an older file without the columns =====
    import tempfile
    from pathlib import Path
    with tempfile.TemporaryDirectory() as folder:
        path = str(Path(folder) / "run1.db")
        conn = db.connect(path)
        world = create_world()
        db.start_run(conn, world, name="give", brain="ai")
        ana = world.agents[0]
        give = Action("give", "berries", 3, "Mia")
        ana.current, ana.progress, ana.duration = give, 30, 60
        world.clock.advance()
        db.save_tick(conn, world, [Decision(0, "Ana", give, decided_by="ai"),
                                   Decision(0, "Ben", Action("rest"), decided_by="ai")], [])
        shown = state_at(conn, 1)["agents"][0]
        assert shown["action"] == {"name": "give", "target": "berries", "amount": 3, "to": "Mia",
                                   "progress": 30, "duration": 60}
        decisions = {e["agent"]: e for e in activity(conn, 1) if e["kind"] == "decision"}
        assert decisions["Ana"]["to"] == "Mia" and decisions["Ben"]["to"] is None
        new_state, new_activity = state_at(conn, 1), activity(conn, 1)
        conn.close()

        # the same file as a run from before give: both columns gone, opened read-only like the server
        writer = sqlite3.connect(path)
        writer.execute("ALTER TABLE actions DROP COLUMN to_agent")
        writer.execute("ALTER TABLE agent_state DROP COLUMN current_to")
        writer.commit()
        writer.close()
        old = sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro", uri=True)
        old.row_factory = sqlite3.Row
        old_state, old_activity = state_at(old, 1), activity(old, 1)
        assert old_state["agents"][0]["action"]["to"] is None
        assert all(e["to"] is None for e in old_activity if e["kind"] == "decision")
        # everything else is the same as before
        new_state["agents"][0]["action"]["to"] = None
        for e in new_activity:
            if e["kind"] == "decision":
                e["to"] = None
        assert (old_state, old_activity) == (new_state, new_activity)
        assert [e["kind"] for e in logs(old, 1)] == ["hour"]     # the logs read it too
        old.close()
    print("give tests passed")

    # ===== errors: the Errors tab =====
    from metrics.sample import agent as agent_of, make_run

    assert settings.TICK_SECONDS == 30, "the tick numbers below assume 30 s ticks (120 steps an hour)"
    NAMES = [name for name, _ in settings.FAMILY]

    def row(result, part, name):
        return next(r for r in result[part]["rows"] if r["agent"] == name)

    def cells(result, part, name):
        """(invalid, fallbacks, impossible, cancelled) as (count, of) pairs, cancelled as a count."""
        r = row(result, part, name)
        return ((r["invalid"]["count"], r["invalid"]["of"]), (r["fallbacks"]["count"], r["fallbacks"]["of"]),
                (r["impossible"]["count"], r["impossible"]["of"]), r["cancelled"]["count"])

    # what happens during each step (saved with snapshot step + 1). Leo dies at snapshot 60, inside the
    # hour before tick 130 (steps 10..129); Mia at snapshot 5, before it.
    def story(world, log):
        s = log.step
        if world.clock.ticks >= 5:
            agent_of(world, "Mia").dead = True
        if world.clock.ticks >= 60:
            agent_of(world, "Leo").dead = True
        if s == 0:
            log.decide("Ben", "rest", by="fallback", reason="fallback: no JSON object found")
            log.event("Ben", "started", "rest", "1800 s")                       # a fallback's: left out
            log.event("Ben", "impossible", "eat", "no food")                    # left out too
        if 1 <= s <= 15:
            log.decide("Ben", "rest")                                           # Ben: 1 fallback of 16
        if s == 2:
            log.decide("Mia", "eat")
            log.event("Mia", "impossible", "eat", "no food")
        if s == 3:                                   # Vera's first answer rejected, the retry fails once
            log.call("Vera", response="no JSON")
            log.call("Vera", purpose="decide-retry", error="RateLimitError")
            log.call("Vera", purpose="decide-retry")
            log.decide("Vera", "rest")
        if s == 9:                                   # the step before the hour window of tick 130
            log.decide("Ana", "pick", "north_bush")
            log.event("Ana", "impossible", "pick", "the bush is empty")
        if s == 10:                                  # the window's first step
            log.decide("Ana", "eat")
            log.event("Ana", "cancelled", "pick", "180/600 s done, chose eat")
            log.event("Ana", "started", "eat", "300 s")
        if s == 11:
            log.decide("Ana", "rest")
            log.event("Ana", "cancelled", "eat", "collapsed")                   # the body, not a choice
        if s == 20:
            log.decide("Leo", "rest", by="fallback")                            # Leo, before he dies
        if s == 130:                                 # tagged 130: the step AFTER snapshot 130
            log.decide("Ana", "go", "forest")
            log.event("Ana", "impossible", "go", "already there")

    conn = db.connect(":memory:")
    make_run(conn, start="2026-12-16 08:00:00", steps=181, fill=story)

    # --- tick 0: no step done, everything 0, nothing to divide by ---
    zero = errors(conn, 0)
    assert zero["tick"] == 0 and zero["hour"]["steps"] == 0 and zero["run"]["steps"] == 0
    assert zero["hour"]["first_tick"] == 0 and zero["hour"]["first_sim_time"] == "2026-12-16 08:00:00"
    for part in ("hour", "run"):
        assert [r["agent"] for r in zero[part]["rows"]] == NAMES + ["family"]
        for r in zero[part]["rows"]:
            assert cells(zero, part, r["agent"]) == ((0, 0), (0, 0), (0, 0), 0)
            assert all(r[k]["share"] is None and r[k]["share_text"] == "-" for k in ("invalid", "fallbacks", "impossible"))
    assert not any(r["dead"] for r in zero["hour"]["rows"])

    # --- less than one hour: the window is every step there is ---
    early = errors(conn, 5)
    assert early["hour"]["first_tick"] == 0 and early["hour"]["steps"] == 5
    assert early["hour"]["rows"] == [{**r, "dead": False} for r in early["run"]["rows"]]
    assert cells(early, "run", "Ben") == ((0, 5), (1, 5), (0, 0), 0)        # the fallback's events left out
    assert cells(early, "run", "Mia") == ((0, 1), (0, 1), (1, 1), 0)
    assert cells(early, "run", "Vera") == ((1, 1), (0, 1), (0, 0), 0)       # one invalid, not two rows
    assert row(early, "run", "Vera")["invalid"]["share_text"] == "100.0%"

    # --- exactly one hour: tick 130 counts steps 10..129, not 9, not 130 ---
    full = errors(conn, 130)
    assert full["hour"]["first_tick"] == 10 and full["hour"]["steps"] == 120
    assert full["hour"]["first_sim_time"] == "2026-12-16 08:05:00"
    assert cells(full, "hour", "Ana") == ((0, 2), (0, 2), (0, 1), 1)        # step 9's impossible is out
    assert cells(full, "run", "Ana") == ((0, 3), (0, 3), (1, 2), 1)         # ...but in the whole run
    assert errors(conn, 131)["run"]["rows"][0]["impossible"]["count"] == 2  # step 130 counts from snapshot 131
    assert row(full, "run", "Ana")["impossible"]["share_text"] == "50.0%"
    # a share of 1/16 rounds like Python: 6.2% (toFixed(1) would say 6.3%)
    assert cells(full, "run", "Ben") == ((0, 16), (1, 16), (0, 0), 0)
    assert row(full, "run", "Ben")["fallbacks"]["share_text"] == "6.2%"
    assert row(full, "run", "Ben")["invalid"]["share_text"] == "0.0%"
    assert cells(full, "hour", "Ben") == ((0, 6), (0, 6), (0, 0), 0)        # steps 10..15

    # --- a dead agent: dead before the window -> "dead"; died inside it -> its counts ---
    assert row(full, "hour", "Mia")["dead"] is True                         # dead since snapshot 5
    assert cells(full, "run", "Mia") == ((0, 1), (0, 1), (1, 1), 0)         # keeps the whole-run numbers
    assert row(full, "hour", "Leo")["dead"] is False                        # died at snapshot 60
    assert cells(full, "hour", "Leo") == ((0, 1), (1, 1), (0, 0), 0)
    assert "dead" not in row(full, "run", "Leo")                            # the whole run has no "dead"
    assert row(errors(conn, 60 + 120), "hour", "Leo")["dead"] is True       # an hour later: dead all hour
    # the family is the sum, dead agents included, and never "dead"
    family = row(full, "hour", "family")
    assert family["family"] and family["dead"] is False
    assert cells(full, "hour", "family") == ((0, 9), (1, 9), (0, 1), 1)
    assert cells(full, "run", "family") == ((1, 22), (2, 22), (2, 3), 1)
    assert row(full, "run", "family")["impossible"]["share_text"] == "66.7%"
    assert errors(conn, 999) is None                                       # not saved
    assert json.loads(json.dumps(full)) == full

    # --- a rules run: no model decisions, so invalid is "-"; fallbacks 0 of all decisions ---
    conn = db.connect(":memory:")
    make_run(conn, steps=10, brain="rules",
             fill=lambda world, log: [log.decide(name, "rest", by="rules") for name in NAMES])
    rules = errors(conn, 10)
    assert cells(rules, "run", "Ana") == ((0, 0), (0, 10), (0, 0), 0)
    assert row(rules, "run", "Ana")["invalid"]["share_text"] == "-"
    assert row(rules, "run", "family")["fallbacks"]["share_text"] == "0.0%"

    # --- the run's own TICK_SECONDS: 60 s ticks make an hour 60 steps ---
    conn = db.connect(":memory:")
    make_run(conn, steps=100, seconds=60)
    assert errors(conn, 100)["hour"]["first_tick"] == 40

    # --- the whole run equals the sum of the days of metrics/errors.py, over two analysis days ---
    from metrics.base import load_run
    from metrics import errors as measured

    def busy(world, log):
        s = log.step
        if world.clock.ticks >= 300:
            agent_of(world, "Vera").dead = True                                 # a dead agent: no_data days
        for i, name in enumerate(NAMES):
            if name == "Vera" and world.clock.ticks > 300:
                continue
            k = s + 3 * i
            if k % 7 == 0:
                log.decide(name, "eat", by="fallback")
                log.event(name, "impossible", "eat", "no food")                  # a fallback's: left out
            elif k % 5 == 0:
                log.decide(name, "eat")
                log.event(name, "impossible", "eat", "no food")
            elif k % 11 == 0:
                log.decide(name, "go", "forest")
                log.event(name, "cancelled", "pick", "60/600 s done, chose go")
                log.event(name, "started", "go", "45 s")
            elif k % 13 == 0:
                log.decide(name, "rest", by="rules")
                log.event(name, "cancelled", "chop", "collapsed")
            elif k % 2 == 0:
                log.decide(name, "rest")
            if k % 17 == 0:
                log.call(name, purpose="decide-retry")

    conn = db.connect(":memory:")
    make_run(conn, start="2026-12-16 04:00:00", steps=6 * 120, fill=busy)   # 04:00..10:00: days 1 and 2
    run = load_run(conn)
    shown = errors(conn, run.latest_tick)

    def day_sum(result, name, key):
        days = result["family"] if name == "family" else result["agents"][name]
        return sum(d[key] or 0 for d in days)

    for name in NAMES + ["family"]:
        r = row(shown, "run", name)
        assert (r["fallbacks"]["count"], r["fallbacks"]["of"]) == (
            day_sum(measured.fallbacks(conn, run), name, "fallbacks"),
            day_sum(measured.fallbacks(conn, run), name, "decisions")), name
        assert (r["impossible"]["count"], r["impossible"]["of"]) == (
            day_sum(measured.impossible_choices(conn, run), name, "impossible"),
            day_sum(measured.impossible_choices(conn, run), name, "choices")), name
        assert r["cancelled"]["count"] == day_sum(measured.abandoned_actions(conn, run), name, "abandoned"), name
    assert row(shown, "run", "family")["fallbacks"]["count"] > 0       # the comparison isn't all zeros
    assert row(shown, "run", "family")["impossible"]["count"] > 0
    assert row(shown, "run", "family")["cancelled"]["count"] > 0
    print("errors tests passed")

    # ===== review: the Agent review page =====
    from metrics.sample import play

    def texts(result, name):
        return [e["text"] for e in agent_in(result, name)["entries"]]

    def agent_in(result, name):
        return next(a for a in result["agents"] if a["name"] == name)

    def line(result, name, text):
        return next(e for e in agent_in(result, name)["entries"] if e["text"] == text)

    assert _reached(7.99, 8.0) == ("up", 8) and _reached(8.0, 8.01) is None
    assert _reached(5.01, 5.0) == ("down", 5) and _reached(5.0, 4.99) is None and _reached(3.0, 3.0) is None
    assert _items(1, "berries") == "1 berry" and _items(2, "berries") == "2 berries" and _items(1, "wood") == "1 wood"

    # the real rules, no model. Ana eats twice, gives, eats from storage; Ben is starving; Vera feeds
    # the fire; Leo collapses; Mia is dead from the start
    def setup(world):
        for name, need in [("Ana", 5.4), ("Ben", 9.995), ("Vera", 2.5), ("Leo", 4.5)]:
            agent_of(world, name).hunger = need
        agent_of(world, "Ana").carrying.add("berries", 3)
        agent_of(world, "Leo").energy = 0.01
        agent_of(world, "Mia").dead = True
        world.storage.add("berries", 1)
        agent_of(world, "Vera").carrying.add("wood", 2)

    plans = {
        "Ana": {0: Action("eat", "berries"), 10: Action("eat", "berries"), 20: Action("give", "berries", 1, "Ben"),
                22: Action("eat", "berries")},
        "Ben": {30: Action("go", "north_bush"), 150: Action("harvest"), 151: Action("harvest"),
                152: Action("store", "wood")},
        "Vera": {0: Action("light"), 5: Action("add_wood", None, 2), 7: Action("rest"), 70: Action("sleep")},
        "Leo": {},
    }
    conn = db.connect(":memory:")
    world = make_run(conn, start="2026-12-16 08:00:00", setup=setup)
    play(conn, world, 240, lambda w, a, step: plans[a.name].get(step))
    r = review(conn, 65)
    assert [a["name"] for a in r["agents"]] == NAMES
    assert r["hours"] == 3 and all(a["full"] is False and a["died"] is None and
                                   a["first_sim_time"] == "2026-12-16 08:00:00" for a in r["agents"])

    # Ana: the two berries in one line, the third (from storage) after the give in its own
    assert texts(r, "Ana") == ["ate 1 berry", "gave 1 berry to Ben", "ate 2 berries"], texts(r, "Ana")
    both = agent_in(r, "Ana")["entries"][-1]
    assert (both["first_time"], both["sim_time"]) == ("2026-12-16 08:05:00", "2026-12-16 08:10:00")
    assert both["change"]["need"] == "hunger"
    assert abs(both["change"]["before"] - (5.4 + 9 / 120)) < 1e-6            # just before the first berry
    assert abs(both["change"]["after"] - (3.4 + 20 / 120)) < 1e-6            # just after the second
    assert agent_in(r, "Ana")["needs"]["hunger"]["start"] == 5.4
    assert agent_in(r, "Ana")["needs"]["hunger"]["last"]["way"] == "down"

    # Ben: reached 10 at the first step, gets a berry; since / dies at (2 h of starving)
    assert texts(r, "Ben") == ["got 1 berry from Ana", "hunger up to 10"], texts(r, "Ben")
    ben_now = agent_in(r, "Ben")
    assert ben_now["needs"]["hunger"]["last"] == {"sim_time": "2026-12-16 08:00:30", "way": "up", "to": 10}
    assert ben_now["starving"] == {"since": "2026-12-16 08:00:30", "dies_at": "2026-12-16 10:00:00"}
    assert agent_in(r, "Ana")["starving"] is None

    # Vera: her "light" was impossible (the fire burns), so it isn't shown; wood, the crossings, rest later
    assert "put 2 wood on the hearth" in texts(r, "Vera") and "hunger up to 3" in texts(r, "Vera")
    assert abs((datetime.fromisoformat(line(r, "Vera", "hunger up to 3")["sim_time"])
                - datetime(2026, 12, 16, 8, 30)).total_seconds()) <= 30
    r = review(conn, 100)
    assert "rested" in texts(r, "Vera") and "fell asleep" in texts(r, "Vera")
    assert line(r, "Vera", "rested")["change"]["need"] == "energy"

    # Leo collapses; the walk of Ben isn't shown; dead Mia has a card without lines
    assert "collapsed: no energy left, fell asleep" in texts(r, "Leo") and "energy down to 0" in texts(r, "Leo")
    assert not any("go" == t or "north_bush" in t for t in texts(r, "Ben"))
    assert agent_in(r, "Mia")["dead"] and agent_in(r, "Mia")["entries"] == []

    # Ben dies exactly when it said; the hours cut the window: 1 h before tick 240 starts at 120
    r = review(conn, 240, hours=1)
    assert all(a["full"] is True and a["first_sim_time"] == "2026-12-16 09:00:00" for a in r["agents"])
    assert agent_in(r, "Ben")["dead"] and agent_in(r, "Ben")["starving"] is None
    assert line(r, "Ben", "died of hunger")["sim_time"] == "2026-12-16 10:00:00"
    assert "gave 1 berry to Ben" not in texts(r, "Ana") and "gave 1 berry to Ben" in texts(review(conn, 240, 2), "Ana")
    assert review(conn, 239, 1)["agents"][1]["starving"]["dies_at"] == "2026-12-16 10:00:00"

    # what a dead agent tried in vain is shown (repeats in one line), but not while it was alive
    assert "tried to store: the storage is in the house" in texts(r, "Ben")
    tried = line(r, "Ben", "tried to harvest: not in the garden (2 times)")
    assert tried["nothing"] is True and (tried["first_time"], tried["sim_time"]) == (
        "2026-12-16 09:15:30", "2026-12-16 09:16:00")
    assert not any("tried" in t for t in texts(review(conn, 239), "Ben") + texts(r, "Vera"))

    # long after a death: still the same hours before it, while the others' hours move on
    at_death = agent_in(r, "Ben")
    assert at_death["died"] == {"sim_time": "2026-12-16 10:00:00", "day": 1}
    play(conn, world, 14 * 120, lambda w, a, step: None)
    later = review(conn, 240 + 14 * 120, hours=1)
    assert agent_in(later, "Ben") == at_death and texts(later, "Ben")[0] == "died of hunger"
    assert agent_in(later, "Ana")["first_sim_time"] > "2026-12-16 10:00:00"
    assert "hunger up to 10" in texts(review(conn, 240 + 14 * 120, hours=3), "Ben")      # what led to it
    assert agent_in(review(conn, 200, hours=1), "Ben")["died"] is None                   # before it: not dead

    # newest first; tick 0 has cards but no lines; a tick that isn't saved
    for a in review(conn, 240)["agents"]:
        shown_times = [e["sim_time"] for e in a["entries"]]
        assert shown_times == sorted(shown_times, reverse=True)
    assert all(a["entries"] == [] and a["needs"]["hunger"]["last"] is None for a in review(conn, 0)["agents"])
    assert review(conn, 99999) is None
    assert json.loads(json.dumps(r)) == r

    # what got nothing: two pick at a bush with one berry; an eater whose last berry was taken; the
    # second one lighting. A talk that raises social is shown, a talk nobody answered isn't
    def setup2(world):
        world.bushes["north_bush"].berries = 1
        for name in ["Leo", "Mia"]:
            agent_of(world, name).place = "north_bush"
        world.storage.add("berries", 1)
        world.hearth.burning = False
        world.hearth.wood = 5

    def choose2(w, a, step):
        if a.name in ("Leo", "Mia"):
            if step == 0:
                return Action("pick")
            return answer(Action("talk"), say="hello") if 25 <= step < 45 else None
        if a.name == "Vera":
            return Action("talk") if step == 25 else None
        return {0: Action("eat", "berries"), 12: Action("light")}.get(step)

    from metrics.sample import answer
    conn = db.connect(":memory:")
    world = make_run(conn, setup=setup2)
    play(conn, world, 65, choose2)
    r = review(conn, 65)
    assert texts(r, "Leo") == ["talked with Mia", "picked 1 berry"], texts(r, "Leo")
    assert texts(r, "Mia") == ["talked with Leo", "picked, but got nothing"], texts(r, "Mia")
    assert line(r, "Mia", "picked, but got nothing")["nothing"] is True
    assert line(r, "Mia", "talked with Leo")["change"]["after"] > line(r, "Mia", "talked with Leo")["change"]["before"]
    assert "ate 1 berry" in texts(r, "Ana") and "lit the fire" in texts(r, "Ana")
    assert "wanted to eat berries, but they were gone" in texts(r, "Ben")
    assert not any("talk" in t for t in texts(r, "Vera"))
    print("review tests passed")

    print("all view tests passed")
