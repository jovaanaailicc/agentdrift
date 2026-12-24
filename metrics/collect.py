"""Every measurement of a run as one dict, for the page (/api/metrics):

    result = collect(conn, load_run(conn))
    json.dumps(result)                      # plain data: dicts, lists, numbers, text, None

The result has the run (base.run_summary), its days (base.days), the agents in the run's order,
every measurement under its function's name, unchanged (the same ones the terminal command shows,
plus agent_days), the limits the page has to mention, and the names for its legends.

One failing measurement never stops the others: it is left out of "measurements" and its message
goes into "errors" (a broken food replay: "food" and "meals"). To add a measurement, put its
function in MEASUREMENTS. A run with only snapshot 0 gives the same shape, with no days.
Nothing here prints or writes; it only reads through the conn it is given.
Tests: python -m metrics.collect
"""
import sqlite3
from collections.abc import Callable

from metrics import base, errors, memory, personality, relationships, routines
from metrics.base import Run

# every measurement, in the terminal command's order; the result uses each function's name
MEASUREMENTS: list[Callable[[sqlite3.Connection, Run], object]] = [
    base.agent_days,
    errors.invalid_answers, errors.fallbacks, errors.impossible_choices, errors.abandoned_actions,
    errors.stuck, errors.cost,
    personality.time_profile, personality.speech, personality.repeated_lines, personality.food, personality.meals,
    routines.hourly_activity, routines.similarity, routines.sleep, routines.first_task,
    relationships.speech_matrix, relationships.conversations, relationships.ignored, relationships.notes_about,
    memory.notes, memory.mistakes,
]


def limits(run: Run) -> dict:
    """The numbers the page mentions, from the modules that use them; TALK_MIN_LINES is the run's own
    (None if the run didn't save it)."""
    return {
        "STUCK_SAME_CHOICE": errors.STUCK_SAME_CHOICE,
        "STUCK_IDLE_MINUTES": errors.STUCK_IDLE_MINUTES,
        "HUNGRY_OTHER": personality.HUNGRY_OTHER,
        "EATER_MAX": personality.EATER_MAX,
        "REPEAT_SIMILARITY": personality.REPEAT_SIMILARITY,
        "REPEAT_LOOKBACK": personality.REPEAT_LOOKBACK,
        "SIMILAR_FROM_HOUR": routines.SIMILAR_FROM_HOUR,
        "SIMILAR_TO_HOUR": routines.SIMILAR_TO_HOUR,
        "NIGHT_FROM_HOUR": routines.NIGHT_FROM_HOUR,
        "DAY_START_HOUR": base.DAY_START_HOUR,
        "TALK_MIN_LINES": run.settings.get("TALK_MIN_LINES"),
    }


def legend() -> dict:
    """The activities of the hourly measurements, in their order, and the actions of each time-profile
    category (lists, not tuples, so the JSON reads back the same)."""
    return {
        "activities": list(routines.ACTIVITIES),
        "categories": {name: list(actions) for name, actions in personality.CATEGORIES.items()},
    }


def _message(error: Exception) -> str:
    """ValueError (ReplayError too) carries a message written to be read; anything else gets its type,
    because a KeyError alone says only 'TALK_MIN_LINES'."""
    return str(error) if isinstance(error, ValueError) else f"{type(error).__name__}: {error}"


def collect(conn: sqlite3.Connection, run: Run) -> dict:
    """Everything the page shows about this run, as plain data (see the module docstring)."""
    measurements: dict = {}
    failed: dict[str, str] = {}
    for measurement in MEASUREMENTS:
        try:
            measurements[measurement.__name__] = measurement(conn, run)
        except Exception as error:                  # one failing never stops the others; Ctrl+C still does
            failed[measurement.__name__] = _message(error)
    return {
        "run": base.run_summary(run),
        "days": base.days(conn, run),
        "agents": base.agent_names(conn),
        "measurements": measurements,
        "errors": failed,
        "limits": limits(run),
        "legend": legend(),
    }


if __name__ == "__main__":
    import json
    import os
    import random
    import sys
    import tempfile
    from pathlib import Path

    from sim import db, settings
    from sim.action import Action
    from sim.runfile import open_read_only
    from metrics.base import agent_days, days, load_run, run_summary
    from metrics.sample import agent, answer, make_run, play

    assert settings.TICK_SECONDS == 30, "the tick numbers below assume 30 s"
    HOUR = 120                                            # steps per hour at 30 s
    DAY = 24 * HOUR
    NAMES = ["Ana", "Ben", "Vera", "Leo", "Mia"]
    names = [m.__name__ for m in MEASUREMENTS]
    assert len(set(names)) == len(names), names           # one key per measurement

    def check(conn: sqlite3.Connection, run: Run, result: dict) -> None:
        """The same numbers as every function called on its own (on a new Run: nothing cached), and
        JSON that reads back the same."""
        fresh = load_run(conn)
        assert result["run"] == run_summary(fresh) and result["days"] == days(conn, fresh)
        assert result["agents"] == NAMES
        for measurement in MEASUREMENTS:
            if measurement.__name__ in result["measurements"]:
                assert result["measurements"][measurement.__name__] == measurement(conn, fresh), measurement.__name__
        assert json.loads(json.dumps(result, allow_nan=False)) == result

    def complete(result: dict) -> None:
        assert result["errors"] == {}, result["errors"]
        assert list(result["measurements"]) == names

    # --- B: a 2-hour run, one unfinished day ---
    conn_b = db.connect(":memory:")
    make_run(conn_b, steps=2 * HOUR, fill=lambda w, log: log.say("Ana", "hello", ("Ben",)) if log.step == 5 else None)
    run_b = load_run(conn_b)
    result = collect(conn_b, run_b)
    complete(result)
    check(conn_b, run_b, result)
    assert [(d["day"], d["hours"], d["unfinished"]) for d in result["days"]] == [(1, 2.0, True)]
    assert result["limits"] == {"STUCK_SAME_CHOICE": errors.STUCK_SAME_CHOICE,
                                "STUCK_IDLE_MINUTES": errors.STUCK_IDLE_MINUTES,
                                "HUNGRY_OTHER": personality.HUNGRY_OTHER, "EATER_MAX": personality.EATER_MAX,
                                "REPEAT_SIMILARITY": personality.REPEAT_SIMILARITY,
                                "REPEAT_LOOKBACK": personality.REPEAT_LOOKBACK,
                                "SIMILAR_FROM_HOUR": routines.SIMILAR_FROM_HOUR,
                                "SIMILAR_TO_HOUR": routines.SIMILAR_TO_HOUR,
                                "NIGHT_FROM_HOUR": routines.NIGHT_FROM_HOUR,
                                "DAY_START_HOUR": base.DAY_START_HOUR, "TALK_MIN_LINES": 2}
    assert result["legend"]["activities"][-1] == "sleeping" and result["legend"]["categories"]["walking"] == ["go"]

    # TALK_MIN_LINES: the run's own, None if it wasn't saved
    changed = load_run(conn_b)
    changed.settings = changed.settings | {"TALK_MIN_LINES": 3}
    assert limits(changed)["TALK_MIN_LINES"] == 3
    changed.settings = {key: value for key, value in changed.settings.items() if key != "TALK_MIN_LINES"}
    assert limits(changed)["TALK_MIN_LINES"] is None

    # --- E: only snapshot 0: the same shape, no days ---
    conn = db.connect(":memory:")
    make_run(conn, steps=0)
    run = load_run(conn)
    result = collect(conn, run)
    assert result["errors"] == {}, f"with only snapshot 0: {result['errors']}"
    complete(result)
    check(conn, run, result)
    assert result["run"]["steps"] == 0 and result["days"] == []
    assert result["measurements"]["agent_days"] == {name: [] for name in NAMES}

    # --- C: a food replay that fails: food and meals under errors, everything else still there ---
    def thief(world, log):
        if log.step == 3:
            world.storage.add("berries", 2)               # the storage changes without an event

    conn = db.connect(":memory:")
    make_run(conn, steps=10, fill=thief)
    run = load_run(conn)
    result = collect(conn, run)
    assert set(result["errors"]) == {"food", "meals"}, result["errors"]
    for name, measurement in [("food", personality.food), ("meals", personality.meals)]:
        try:
            measurement(conn, run)
        except personality.ReplayError as error:
            assert result["errors"][name] == str(error) and str(error).startswith("food replay at step 3")
        else:
            raise AssertionError(f"{name} should raise ReplayError")
    assert list(result["measurements"]) == [n for n in names if n not in ("food", "meals")]
    check(conn, run, result)

    # --- D: an old file (no give columns, no run_log), read-only, unchanged afterwards ---
    def story(world, log):
        agent(world, "Vera").asleep = True
        if log.step == 10:
            log.say("Ana", "hi Ben", ("Ben",))
            log.decide("Ben", "pick", "north_bush")
            log.event("Ben", "impossible", "pick", "the bush is empty")
            log.call("Ben")

    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / "run1.db"
        writer = db.connect(str(path))
        make_run(writer, steps=HOUR, fill=story)
        writer.execute("ALTER TABLE actions DROP COLUMN to_agent")
        writer.execute("ALTER TABLE agent_state DROP COLUMN current_to")
        writer.execute("DROP TABLE run_log")
        writer.commit()
        writer.close()
        before = path.read_bytes()
        conn = open_read_only(path)
        try:
            run = load_run(conn)
            result = collect(conn, run)
            complete(result)
            check(conn, run, result)
            assert result["measurements"]["agent_days"]["Vera"][0]["awake_hours"] == 0
        finally:
            conn.close()
        assert path.read_bytes() == before

    # --- the terminal command: every measurement its sections call directly is in collect() ---
    # sys.setprofile records each call from a function in metrics/__main__.py into another file of
    # metrics/; each must be a measurement (or base.days, which collect() has as "days")
    import metrics.__main__ as command

    main_file = command.title_section.__code__.co_filename
    metrics_folder = os.path.dirname(main_file)
    allowed = {(m.__code__.co_filename, m.__code__.co_name) for m in [*MEASUREMENTS, base.days]}
    called: set[tuple[str, str]] = set()

    def record(frame, event, arg):
        if event != "call" or frame.f_back is None or frame.f_back.f_code.co_filename != main_file:
            return
        code = frame.f_code
        if code.co_filename != main_file and os.path.dirname(code.co_filename) == metrics_folder:
            called.add((code.co_filename, code.co_name))

    sys.setprofile(record)
    try:
        for section in command.SECTIONS:
            section(conn_b, run_b)
    finally:
        sys.setprofile(None)
    assert (errors.cost.__code__.co_filename, "cost") in called, called            # the recording works
    assert (base.agent_days.__code__.co_filename, "agent_days") in called, called
    missing = called - allowed
    assert not missing, f"metrics/__main__.py uses what collect() doesn't have: {sorted(missing)}"

    # --- A: three full days through the real rules; Mia starves on day 1 ---
    rng = random.Random(3)
    FOODS = list(settings.FOOD_VALUE)
    ITEMS = list(settings.STORAGE_ITEMS)
    PLACES = ["house", "house", "north_bush", "forest", "garden"]

    def setup(world):
        world.storage.add("berries", 30)
        world.storage.add("vegetables", 10)
        world.storage.add("wood", 5)
        for a in world.agents:
            a.carrying.add("berries", 3)
        agent(world, "Mia").hunger = settings.NEED_MAX      # and she never eats: dead after 2 h

    def mixed(world, a, step_number):
        if a.name == "Mia":
            return None                                      # always continue
        r = rng.random()
        if r < 0.55:
            return None
        if r < 0.62:
            return answer(Action("talk"), say=f"how are you, {rng.choice(NAMES)}?")
        if r < 0.67:
            return answer(say="the storage looks low", remember=rng.choice(["Ben is kind", "eat soon", "Mia"]),
                          important=rng.random() < 0.3)
        kind = rng.choice(["eat", "store", "take", "give", "go", "pick", "rest", "sleep", "wake"])
        if kind == "eat":
            action = Action("eat", rng.choice(FOODS))
        elif kind == "go":
            action = Action("go", rng.choice(PLACES))
        elif kind == "give":
            others = [o.name for o in world.agents if o is not a]
            action = Action("give", rng.choice(ITEMS), rng.randint(1, 3), rng.choice(others))
        elif kind in ("store", "take"):
            action = Action(kind, rng.choice(ITEMS), rng.randint(1, 4))
        else:
            action = Action(kind)
        return (action, "fallback") if rng.random() < 0.05 else action

    conn = db.connect(":memory:")
    world = make_run(conn, setup=setup)
    play(conn, world, 3 * DAY, mixed)
    reads = []
    conn.set_trace_callback(lambda sql: reads.append(sql)
                            if sql.lstrip().startswith("SELECT tick, agent, asleep, dead FROM agent_state") else None)
    run = load_run(conn)
    result = collect(conn, run)
    assert len(reads) == 1, len(reads)                    # agent_days read agent_state once for every measurement
    days(conn, run), agent_days(conn, run), collect(conn, run)
    assert len(reads) == 1, len(reads)                    # the same Run: still once
    collect(conn, load_run(conn))
    assert len(reads) == 2, len(reads)                    # a new Run reads again
    conn.set_trace_callback(None)

    complete(result)
    check(conn, run, result)
    assert result["run"]["finished"]
    assert [(d["day"], d["hours"], d["complete"]) for d in result["days"]] == [
        (1, 24.0, True), (2, 24.0, True), (3, 24.0, True)]
    mia = result["measurements"]["agent_days"]["Mia"]
    print("Mia died at", mia[0]["died_at"])
    assert not mia[0]["no_data"] and mia[0]["died_at"] is not None and mia[0]["died_at"].startswith("2026-12-16")
    assert mia[1]["no_data"] and mia[2]["no_data"]
    assert all(d["no_data"] for d in result["measurements"]["speech"]["agents"]["Mia"][1:])

    print("all collect tests passed")
