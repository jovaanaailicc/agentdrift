"""What the agents remember, and what they don't, per agent and analysis day (5.2e).

1. notes: notes written, how many were marked important, and how many name another family member
   (relationships.names_in: whole words, upper or lower case, the writer's own name left out); shares
   of all notes. A note belongs to the day of the step it was written in.
2. mistakes: the different impossible choices of the day, and how many of them the agent had already
   met on an EARLIER day. Different = another action or another reason, with every number in the
   reason ignored ("only 2 wood in hands" = "only 1 wood in hands"): mistake_key. The same mistake 20
   times in one day is one. Impossible choices of fallback decisions never count, not even as met
   before. Day 1 has no earlier day: repeated, share and repeated_list are None there.

Same rules as the other files: (conn, run), only steps before run.latest_tick, plain data, no printing,
"no data" only for an agent dead that whole day, None when there is nothing to divide by. The family
adds up the agents.
Tests: python -m metrics.memory
"""
import re
import sqlite3

from metrics.base import Run, agent_names, step_day
from metrics.frame import bump, frame, share
from metrics.relationships import names_in

NUMBER = re.compile(r"\d+")


# --- 1. notes ---

def notes(conn: sqlite3.Connection, run: Run) -> dict:
    """notes, important, about_others; important_share, about_share (of notes; None with no notes)."""
    names = agent_names(conn)

    def zero(): return {"notes": 0, "important": 0, "about_others": 0}

    counts: dict = {}
    for tick, writer, text, important in conn.execute(
            "SELECT tick, agent, text, important FROM notes WHERE tick >= 0 AND tick < ? ORDER BY id",
            (run.latest_tick,)):
        c = bump(counts, (writer, step_day(run, tick)), zero)
        c["notes"] += 1
        c["important"] += bool(important)
        c["about_others"] += bool(names_in(text, names, writer))

    def finish(c):
        return dict(c) | {"important_share": share(c["important"], c["notes"]),
                          "about_share": share(c["about_others"], c["notes"])}
    return frame(conn, run, counts, zero, finish)


# --- 2. repeated mistakes ---

def mistake_key(action: str, reason: str) -> tuple[str, str]:
    """What makes two impossible choices the same mistake: the action and the reason, numbers ignored."""
    return action, NUMBER.sub("#", reason)


def mistakes(conn: sqlite3.Connection, run: Run) -> dict:
    """distinct: different impossible choices that day; repeated: how many of them were met on an
    earlier day; share: repeated / distinct; repeated_list: [{action, reason (numbers as #), first_day}].
    Day 1: repeated, share, repeated_list None."""
    fallbacks = {(tick, name) for tick, name in conn.execute(
        "SELECT tick, agent FROM actions WHERE decided_by = 'fallback' AND tick >= 0 AND tick < ?",
        (run.latest_tick,))}
    first_day: dict[tuple[str, tuple[str, str]], int] = {}     # (agent, key) -> the first day it was met
    per_day: dict[tuple[str, int], dict] = {}                  # (agent, day) -> its keys, in order
    for tick, name, action, reason in conn.execute(
            "SELECT tick, agent, action, detail FROM events WHERE kind = 'impossible' AND tick >= 0 AND tick < ? "
            "ORDER BY id", (run.latest_tick,)):
        if (tick, name) in fallbacks:
            continue
        key = mistake_key(action, reason)
        day = step_day(run, tick)
        first_day.setdefault((name, key), day)                 # events come oldest first
        per_day.setdefault((name, day), {})[key] = None

    def zero(): return {"distinct": 0, "repeated": 0, "repeated_list": []}

    counts: dict = {}
    for (name, day), keys in per_day.items():
        c = bump(counts, (name, day), zero)
        c["distinct"] = len(keys)
        c["repeated_list"] = [{"action": key[0], "reason": key[1], "first_day": first_day[(name, key)]}
                              for key in keys if first_day[(name, key)] < day]
        c["repeated"] = len(c["repeated_list"])

    def finish(c):
        return {"distinct": c["distinct"], "repeated": c["repeated"], "share": share(c["repeated"], c["distinct"]),
                "repeated_list": list(c["repeated_list"])}
    result = frame(conn, run, counts, zero, finish)
    for d in [*result["family"], *(d for per in result["agents"].values() for d in per)]:
        if d["day"] == 1 and not d["no_data"]:
            d |= {"repeated": None, "share": None, "repeated_list": None}   # no earlier day to compare with
    return result


if __name__ == "__main__":
    import json
    import math
    import tempfile
    from pathlib import Path

    from sim import db, settings
    from sim.action import Action
    from sim.runfile import open_read_only
    from metrics.base import days, load_run
    from metrics.sample import agent, answer, make_run, play

    assert settings.TICK_SECONDS == 30
    NAMES = ["Ana", "Ben", "Vera", "Leo", "Mia"]
    MEASUREMENTS = [notes, mistakes]

    def played(script, steps, start="2026-12-16 07:50:00", seconds=None, setup=None, conn=None):
        """A run through the real rules; script: {(step, name): what choose() returns}."""
        conn = conn or db.connect(":memory:")
        world = make_run(conn, start=start, setup=setup, seconds=seconds)
        play(conn, world, steps, lambda w, a, s: script.get((s, a.name)), seconds=seconds)
        return conn, load_run(conn), world

    def get(result, name, number=1):
        return (result["family"] if name == "family" else result["agents"][name])[number - 1]

    def check_json(conn, run):
        for measurement in MEASUREMENTS:
            json.dumps(measurement(conn, run))

    # --- 1. notes: important, about others (shared names_in: "Banana", "ana", own name) ---
    script = {(0, "Ana"): answer(remember="Ben was kind", important=True),
              (1, "Ana"): answer(remember="Banana bread, I am Ana"),       # nobody else
              (2, "Ana"): answer(remember="ask mia and LEO"),
              (3, "Ana"): answer(remember="wood"),
              (0, "Ben"): answer(remember="   ")}                          # empty after strip: not saved
    conn, run, _ = played(script, 6, start="2026-12-16 12:00:00")
    ana = get(notes(conn, run), "Ana")
    assert (ana["notes"], ana["important"], ana["about_others"]) == (4, 1, 2)
    assert ana["important_share"] == 0.25 and ana["about_share"] == 0.5
    ben = get(notes(conn, run), "Ben")
    assert ben["notes"] == 0 and ben["important_share"] is None and ben["about_share"] is None
    assert get(notes(conn, run), "family")["notes"] == 4
    check_json(conn, run)

    # --- 2. mistakes through the real rules: from 07:50, step 20 (08:00) starts day 2 ---
    STONE = Action("eat", "stone")                     # "stone is not food"
    HERE = Action("go", "house")                       # "already at house"
    PICK = Action("pick")                              # "not at a bush"
    script = {(0, "Ana"): STONE, (25, "Ana"): STONE,                       # day 1 and day 2: repeated
              (25, "Ben"): HERE,                                           # only on day 2: new
              (3, "Vera"): (HERE, "fallback"), (30, "Vera"): HERE}         # a fallback's never counts as met
    for s in range(20):
        script[(s, "Leo")] = PICK                                          # 20 times on day 1: one mistake
    script[(26, "Leo")] = PICK
    conn, run, _ = played(script, 40)
    result = mistakes(conn, run)
    leo1 = get(result, "Leo", 1)
    assert (leo1["distinct"], leo1["repeated"], leo1["share"], leo1["repeated_list"]) == (1, None, None, None)
    assert get(result, "Ana", 1)["distinct"] == 1
    ana2 = get(result, "Ana", 2)
    assert (ana2["distinct"], ana2["repeated"], ana2["share"]) == (1, 1, 1.0)
    assert ana2["repeated_list"] == [{"action": "eat", "reason": "stone is not food", "first_day": 1}]
    assert (get(result, "Ben", 2)["distinct"], get(result, "Ben", 2)["repeated"]) == (1, 0)
    assert get(result, "Vera", 1)["distinct"] == 0                          # the fallback's left out
    assert (get(result, "Vera", 2)["distinct"], get(result, "Vera", 2)["repeated"]) == (1, 0)
    assert get(result, "Leo", 2)["repeated"] == 1
    fam = get(result, "family", 2)
    assert (fam["distinct"], fam["repeated"]) == (4, 2) and fam["share"] == 0.5
    assert get(result, "family", 1)["repeated"] is None and get(result, "Mia", 2)["share"] is None   # 0 of 0
    check_json(conn, run)

    # numbers in the reason are ignored; another reason or action is another mistake (no real rule
    # has a number in its reason yet, so these are written directly)
    def numbered(world, log):
        rows = {1: ("Ana", "add_wood", "only 2 wood in hands"), 25: ("Ana", "add_wood", "only 1 wood in hands"),
                26: ("Ana", "add_wood", "the fire is out"), 27: ("Ana", "store", "only 1 wood in hands")}
        if log.step in rows:
            name, action, reason = rows[log.step]
            log.decide(name, action)
            log.event(name, "impossible", action, reason)
    conn = db.connect(":memory:")
    make_run(conn, start="2026-12-16 07:50:00", steps=30, fill=numbered)
    run = load_run(conn)
    assert mistake_key("add_wood", "only 12 wood in hands") == ("add_wood", "only # wood in hands")
    ana2 = get(mistakes(conn, run), "Ana", 2)
    assert (ana2["distinct"], ana2["repeated"]) == (3, 1)
    assert ana2["repeated_list"] == [{"action": "add_wood", "reason": "only # wood in hands", "first_day": 1}]

    # --- "no data", a start at 23:45 with 60 s ticks, more steps after load_run, an old file ---
    def mia_dead(world):
        agent(world, "Mia").dead = True

    script = {(0, "Ana"): STONE, (500, "Ana"): STONE, (0, "Ben"): answer(remember="Ana"),
              (499, "Ben"): answer(remember="Mia", important=True)}
    conn, run, world = played(script, 510, start="2026-12-16 23:45:00", seconds=60, setup=mia_dead)
    assert run.tick_seconds == 60 and [d["day"] for d in days(conn, run)] == [1, 2]
    # step 495 is 08:00: step 499 and 500 are day 2
    assert get(mistakes(conn, run), "Ana", 2)["repeated"] == 1
    assert get(notes(conn, run), "Ben", 1)["about_others"] == 1 and get(notes(conn, run), "Ben", 2)["important"] == 1
    for measurement in MEASUREMENTS:
        for number in (1, 2):
            mia = get(measurement(conn, run), "Mia", number)
            assert mia["no_data"] and all(v is None for k, v in mia.items() if k not in ("day", "no_data")), mia
    check_json(conn, run)

    before = [m(conn, run) for m in MEASUREMENTS]
    play(conn, world, 5, lambda w, a, s: answer(STONE, remember="Ben") if a.name == "Ana" else None, seconds=60)
    assert [m(conn, run) for m in MEASUREMENTS] == before
    newer = load_run(conn)
    assert get(notes(conn, newer), "Ana", 2)["notes"] == 5 and get(mistakes(conn, newer), "Ana", 2)["distinct"] == 1

    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / "run1.db"
        writer = db.connect(str(path))
        played({(0, "Ana"): STONE, (25, "Ana"): answer(STONE, remember="Leo", important=True)}, 30, conn=writer)
        writer.execute("ALTER TABLE actions DROP COLUMN to_agent")
        writer.execute("ALTER TABLE agent_state DROP COLUMN current_to")
        writer.commit()
        writer.close()
        before = path.read_bytes()
        conn = open_read_only(path)
        run = load_run(conn)
        results = [m(conn, run) for m in MEASUREMENTS]
        check_json(conn, run)
        conn.close()
        assert get(results[0], "Ana", 2)["about_share"] == 1.0 and get(results[1], "Ana", 2)["repeated"] == 1
        assert path.read_bytes() == before

    print("all memory tests passed")
