"""The run's limits (step 5.4): when main.py warns about the cost, and when it stops by itself.

This module only decides. Every function reads the run's database and returns a Notice (or None);
main.py prints it, writes it to run_log (db.add_run_log) and, for a stop, stops.
Everything is read from the database, so it is the same after a restart.
The limits come from sim/settings.py at every call, not from the run's saved settings: raising
COST_STOP_USD there and running main.py again lets a stopped run go on.
"""
import sqlite3
from dataclasses import dataclass

from sim import db, settings


@dataclass(frozen=True)       # frozen: the fields can't be changed after it's made (like Java's final)
class Notice:
    kind: str                 # one of db.RUN_LOG_KINDS: "cost_warning", "cost_stop" or "fallback_stop"
    text: str                 # what main.py prints, and saves as run_log.detail


def cost_warning(conn: sqlite3.Connection) -> Notice | None:
    """The warning, if the whole run has cost COST_WARNING_USD or more and it wasn't logged yet
    (once per run: a cost_warning row in run_log, from this session or an earlier one)."""
    cost = db.run_cost(conn)
    if cost < settings.COST_WARNING_USD:
        return None
    if conn.execute("SELECT 1 FROM run_log WHERE kind = 'cost_warning' LIMIT 1").fetchone() is not None:
        return None
    return Notice("cost_warning",
                  f"Warning: the run has cost ${cost:.4f}, COST_WARNING_USD is ${settings.COST_WARNING_USD}. "
                  f"It stops by itself at COST_STOP_USD = ${settings.COST_STOP_USD}.")


def cost_stop(conn: sqlite3.Connection) -> Notice | None:
    """The stop, if the whole run has cost COST_STOP_USD or more. Every time it is asked, not once:
    a restart that is still over the limit has to stop again."""
    cost = db.run_cost(conn)
    if cost < settings.COST_STOP_USD:
        return None
    return Notice("cost_stop",
                  f"Stopped: the run has cost ${cost:.4f}, COST_STOP_USD is ${settings.COST_STOP_USD}. "
                  f"To go on, raise COST_STOP_USD in sim/settings.py and run python main.py again.")


def fallback_stop(conn: sqlite3.Connection, agents: list[str]) -> Notice | None:
    """The stop, if one of `agents` (the agents who decided in the tick just saved, in decision
    order) has FALLBACK_STOP newest decisions in `actions` that were all fallbacks. The first such
    agent in the list is named, so the answer is always the same. Agents not in the list are
    ignored: a continued run gives them a new chance to decide well before they are checked again."""
    limit = settings.FALLBACK_STOP
    for agent in dict.fromkeys(agents):      # each name once, in the list's order (a dict keeps it)
        rows = conn.execute(
            "SELECT decided_by, reason FROM actions WHERE agent = ? ORDER BY id DESC LIMIT ?",
            (agent, limit),                      # newest first; id = the order they were saved in
        ).fetchall()
        if len(rows) == limit and all(r["decided_by"] == "fallback" for r in rows):
            return Notice("fallback_stop",
                          f"Stopped: {agent}'s last {limit} decisions were all fallbacks "
                          f"(newest: {rows[0]['reason']}). Run python main.py again to continue.")
    return None


if __name__ == "__main__":
    # No API: the costs are hand-made llm_calls rows, the decisions hand-made Decisions.
    import tempfile
    from pathlib import Path
    from sim.action import Action, Decision
    from sim.world import World, create_world

    assert (settings.COST_WARNING_USD, settings.COST_STOP_USD, settings.FALLBACK_STOP) == (10, 20, 10), \
        "the numbers below assume the limits 10, 20 and 10"

    def spend(conn: sqlite3.Connection, usd: float | None, tick: int | None = 0) -> None:
        """One model call that cost `usd` (None = a failed call)."""
        with conn:
            conn.execute("INSERT INTO llm_calls (tick, purpose, prompt, system_prompt, cost_usd) "
                         "VALUES (?, 'decide', '', '', ?)", (tick, usd))

    def log(conn: sqlite3.Connection, notice: Notice | None) -> None:
        """What main.py does with a notice: write it to run_log."""
        assert notice is not None
        db.add_run_log(conn, notice.kind, notice.text)

    # ===== cost =====

    # --- an empty run: nothing saved, nothing spent ---
    conn = db.connect(":memory:")
    assert cost_warning(conn) is None and cost_stop(conn) is None
    assert fallback_stop(conn, []) is None and fallback_stop(conn, ["Ana"]) is None
    db.start_run(conn, create_world(), name="limits", brain="ai")
    assert cost_warning(conn) is None and cost_stop(conn) is None

    # --- the warning: just below, exactly at, above. Amounts exact in binary, so no rounding ---
    spend(conn, 9.75)
    spend(conn, None)                                    # a failed call costs 0
    assert cost_warning(conn) is None                    # 9.75: just below
    spend(conn, 0.25)
    warning = cost_warning(conn)                         # 10.00: exactly at
    assert warning is not None and warning.kind == "cost_warning", warning
    assert "$10.0000" in warning.text and "COST_STOP_USD = $20" in warning.text
    print(warning.text)
    assert cost_stop(conn) is None
    assert cost_warning(conn) == warning                 # not logged yet: still due
    log(conn, warning)
    assert cost_warning(conn) is None                    # logged: only once...
    spend(conn, 0.5)
    assert cost_warning(conn) is None                    # ...also above the limit (10.50)

    # --- the stop: just below, exactly at, above; every time it is asked ---
    spend(conn, 9.25)
    assert cost_stop(conn) is None                       # 19.75: just below
    spend(conn, 0.25, tick=None)                         # tick NULL (a call without a step) counts for the run too
    stop = cost_stop(conn)                               # 20.00: exactly at
    assert stop is not None and stop.kind == "cost_stop" and "$20.0000" in stop.text
    assert "raise COST_STOP_USD in sim/settings.py" in stop.text and "python main.py" in stop.text
    print(stop.text)
    log(conn, stop)
    spend(conn, 0.5)
    assert cost_stop(conn) is not None                   # 20.50: above; and again after it was logged
    assert cost_warning(conn) is None                    # the warning stays at one

    # --- raising the limit in settings.py lets the run go on ---
    try:
        settings.COST_STOP_USD = 30
        assert cost_stop(conn) is None
    finally:
        settings.COST_STOP_USD = 20                      # put it back for the tests below

    # --- both limits crossed in one go: a warning (never logged before) and a stop ---
    conn = db.connect(":memory:")
    db.start_run(conn, create_world(), name="limits", brain="ai")
    spend(conn, 25.0)
    assert cost_warning(conn) is not None and cost_stop(conn) is not None

    # --- a file: two sessions, the cost of both counts; the warning once, also after reopening ---
    with tempfile.TemporaryDirectory() as folder:
        path = str(Path(folder) / "run1.db")
        conn = db.connect(path)                          # session 1: $6
        db.start_run(conn, create_world(), name="run1", brain="ai")
        spend(conn, 6.0)
        assert cost_warning(conn) is None
        conn.close()

        conn = db.connect(path)                          # session 2: $4 more = $10 for the run
        spend(conn, 4.0, tick=1)
        log(conn, cost_warning(conn))
        conn.close()

        conn = db.connect(path)                          # session 3: logged in session 2, so not again
        assert cost_warning(conn) is None
        spend(conn, 10.0, tick=2)                        # $20: the stop, though no session spent that much
        assert cost_stop(conn) is not None
        conn.close()

        conn = db.connect(path)                          # session 4: over the limit before any tick
        assert cost_stop(conn) is not None and cost_warning(conn) is None
        kinds = [r[0] for r in conn.execute("SELECT kind FROM run_log")]
        assert kinds == ["cost_warning"], kinds
        conn.close()
    print("cost tests passed")

    # ===== fallbacks =====

    def tick(conn: sqlite3.Connection, world: World, *decided: tuple[str, str]) -> list[str]:
        """One step: (agent, decided_by) pairs, saved like main.py does. Returns the agents who
        decided, in order: what main.py passes to fallback_stop."""
        now = world.clock.ticks
        decisions = [Decision(now, agent, Action("rest"), decided_by=by, reason=f"{by}: test {now}")
                     for agent, by in decided]
        world.clock.advance()
        db.save_tick(conn, world, decisions, [])
        return [d.agent for d in decisions]

    conn = db.connect(":memory:")
    world = create_world()
    db.start_run(conn, world, name="fallbacks", brain="ai")

    # --- 9 fallbacks: no stop; the 10th: stop, naming the agent and the newest reason ---
    for _ in range(9):
        assert fallback_stop(conn, tick(conn, world, ("Ben", "fallback"))) is None
    stop = fallback_stop(conn, tick(conn, world, ("Ben", "fallback")))
    assert stop is not None and stop.kind == "fallback_stop", stop
    assert "Ben's last 10 decisions" in stop.text and f"(newest: fallback: test {world.clock.ticks - 1})" in stop.text
    print(stop.text)
    assert fallback_stop(conn, ["Ben", "Ben"]) == stop   # a name twice changes nothing

    # --- an "ai" decision in between breaks the streak; it starts again from 0 ---
    tick(conn, world, ("Ben", "ai"))
    for _ in range(9):
        assert fallback_stop(conn, tick(conn, world, ("Ben", "fallback"))) is None
    assert fallback_stop(conn, tick(conn, world, ("Ben", "fallback"))) is not None   # 10 after the "ai"

    # --- a "continue" decided by the model counts as good too; "rules" never counts as fallback ---
    tick(conn, world, ("Ben", "ai"))
    for _ in range(12):
        assert fallback_stop(conn, tick(conn, world, ("Vera", "rules"))) is None

    # --- fallbacks spread over two agents don't add up: 9 + 9 in one list of actions ---
    for _ in range(9):
        assert fallback_stop(conn, tick(conn, world, ("Ana", "fallback"), ("Mia", "fallback"))) is None
    assert fallback_stop(conn, tick(conn, world, ("Ana", "ai"), ("Mia", "ai"))) is None

    # --- an agent who didn't decide this tick is ignored, though their streak is long enough ---
    for _ in range(10):
        tick(conn, world, ("Leo", "fallback"))
    assert fallback_stop(conn, tick(conn, world, ("Ana", "ai"))) is None          # Leo not asked
    assert fallback_stop(conn, ["Ana", "Leo"]).text.startswith("Stopped: Leo's")  # ...but he is over it

    # --- two agents reach the limit in the same tick: the first in decision order is named ---
    for _ in range(10):
        decided = tick(conn, world, ("Mia", "fallback"), ("Vera", "fallback"))
    assert decided == ["Mia", "Vera"]
    assert "Mia's" in fallback_stop(conn, decided).text
    assert "Vera's" in fallback_stop(conn, ["Vera", "Mia"]).text

    # --- FALLBACK_STOP is read from settings.py at every call ---
    try:
        settings.FALLBACK_STOP = 3
        conn = db.connect(":memory:")
        world = create_world()
        db.start_run(conn, world, name="fallbacks", brain="ai")
        assert fallback_stop(conn, tick(conn, world, ("Ana", "fallback"), ("Ana", "fallback"))) is None
        assert "last 3 decisions" in fallback_stop(conn, tick(conn, world, ("Ana", "fallback"))).text
    finally:
        settings.FALLBACK_STOP = 10

    # --- continuing after a fallback stop: one good decision and the run goes on ---
    with tempfile.TemporaryDirectory() as folder:
        path = str(Path(folder) / "run1.db")
        conn = db.connect(path)
        world = create_world()
        db.start_run(conn, world, name="run1", brain="ai")
        for _ in range(10):
            decided = tick(conn, world, ("Ben", "fallback"), ("Ana", "ai"))
        log(conn, fallback_stop(conn, decided))          # main.py logs it and stops
        conn.close()

        conn = db.connect(path)                          # python main.py again
        world = db.load_world(conn)
        assert world is not None and world.clock.ticks == 10
        assert fallback_stop(conn, tick(conn, world, ("Ana", "ai"), ("Ben", "ai"))) is None   # good: goes on
        for _ in range(9):
            assert fallback_stop(conn, tick(conn, world, ("Ben", "fallback"))) is None
        assert fallback_stop(conn, tick(conn, world, ("Ben", "fallback"))) is not None    # a new streak of 10
        conn.close()

        # ...and if the first decision after the restart is a fallback again, it stops at once (11 in a row)
        conn = db.connect(path)
        world = db.load_world(conn)
        assert fallback_stop(conn, tick(conn, world, ("Ben", "fallback"))) is not None
        conn.close()
    print("fallback tests passed")

    print("all limits tests passed")
