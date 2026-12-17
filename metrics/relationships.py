"""How the family treat each other, per agent (or pair) and analysis day (5.2e).

1. speech_matrix: per speaker and day, lines said (heard or not; unheard: by nobody) and heard_by:
   {listener: lines that listener heard}. A line three people heard counts once in lines and once
   for each of them. A listener dead that whole day is None.
2. conversations: one conversation = every "finished" talk event of the same step whose agents were
   at the same place in snapshot N (nobody moves during a talk). For each pair in it: real if both got
   "with ...", otherwise failed. "no answer" has no pair. A conversation belongs to the day of the step
   it ended in. Talks that never finished (cancelled: the agent left, collapsed or died) aren't
   conversations. Per pair ("Ana + Ben") and day: real, failed.
3. ignored: per agent and day, the agent's talks that ended with nobody really answering:
   "no answer" after the agent said at least 1 line, or "not enough was said" after the agent said at
   least TALK_MIN_LINES (the run's own): so the agent alone said enough. The other failed talks are
   counted in other_failed (silent: "no answer" with no line; not_enough: "not enough was said" with
   fewer lines; said_too_little), and failed talks started by a fallback only in fallback.
   Lines said = agent_state.talk_lines of snapshot N+1, or of snapshot N if the agent started a new
   talk later in the same step (a new talk starts counting from 0; see step() and count_line()).
4. notes_about: per writer and day, about: {person: notes naming them} (names_in: whole words, upper or
   lower case; a note naming two people counts for both; the writer's own name doesn't count). People
   dead that day still get a count: they can be written about.

Same rules as the other files: (conn, run), only steps before run.latest_tick, plain data, no printing,
"no data" only for an agent dead that whole day. speech_matrix and notes_about have no family; the
family of ignored adds up the agents.
Tests: python -m metrics.relationships
"""
import json
import re
import sqlite3

from sim.clock import TIME_FORMAT
from metrics.base import Run, agent_days, agent_names, days, step_day, tick_time
from metrics.frame import bump, frame

NO_ANSWER = "no answer"                     # finish_talk: alone at the end
NOT_ENOUGH = "not enough was said"          # talk_outcome: fewer than 2 said enough
TOO_LITTLE = "said too little"              # talk_outcome: "said too little (with Ana, Ben)"
WITH = "with "                              # talk_outcome: "with Ana, Ben" = said enough, real


def names_in(text: str, names: list[str], own: str | None = None) -> set[str]:
    """The family names in a text: whole words, upper or lower case ("ana", "Ana's"; not "Banana");
    `own` (the writer) left out. Shared with memory.py."""
    return {name for name in names
            if name != own and re.search(rf"\b{re.escape(name)}\b", text, re.IGNORECASE)}


# --- 1. speech matrix ---

def speech_matrix(conn: sqlite3.Connection, run: Run) -> dict:
    """{"agents": {speaker: [one dict per day]}}: lines, unheard, heard_by ({every other agent: lines
    they heard, None if they were dead that whole day})."""
    def zero(): return {"lines": 0, "unheard": 0, "heard_by": {}}

    counts: dict = {}
    for tick, speaker, listeners in conn.execute(
            "SELECT tick, speaker, listeners FROM messages WHERE tick >= 0 AND tick < ? ORDER BY id",
            (run.latest_tick,)):
        c = bump(counts, (speaker, step_day(run, tick)), zero)
        heard = json.loads(listeners)
        c["lines"] += 1
        c["unheard"] += heard == []
        for who in heard:
            c["heard_by"][who] = c["heard_by"].get(who, 0) + 1

    def finish(c):
        return {"lines": c["lines"], "unheard": c["unheard"], "heard_by": dict(c["heard_by"])}
    result = frame(conn, run, counts, zero, finish, with_family=False)
    alive = agent_days(conn, run)
    for name, per_day in result["agents"].items():           # every listener gets a value
        for i, d in enumerate(per_day):
            if not d["no_data"]:
                d["heard_by"] = {other: None if alive[other][i]["no_data"] else d["heard_by"].get(other, 0)
                                 for other in alive if other != name}
    return result


# --- 2. conversations ---

def conversation_list(conn: sqlite3.Connection, run: Run) -> list[dict]:
    """Every conversation, oldest first: step, day, time (when the step started), place,
    members ({agent: their finished detail}, in event order)."""
    groups: dict[tuple[int, str], dict[str, str]] = {}
    for step, name, detail, place in conn.execute(
            "SELECT e.tick, e.agent, e.detail, s.place FROM events e "
            "JOIN agent_state s ON s.tick = e.tick AND s.agent = e.agent "
            "WHERE e.kind = 'finished' AND e.action = 'talk' AND e.tick >= 0 AND e.tick < ? ORDER BY e.id",
            (run.latest_tick,)):
        groups.setdefault((step, place), {})[name] = detail
    return [{"step": step, "day": step_day(run, step), "time": tick_time(run, step).strftime(TIME_FORMAT),
             "place": place, "members": members}
            for (step, place), members in groups.items()]


def conversations(conn: sqlite3.Connection, run: Run) -> dict:
    """{"pairs": [{"pair": [a, b], "name": "Ana + Ben", "days": [one dict per day]}]}, pairs in the
    run's order; a day dict: day, no_data (one of the two dead that whole day), real, failed."""
    names = agent_names(conn)
    alive = agent_days(conn, run)
    counted: dict[tuple[str, str, int], dict] = {}
    for c in conversation_list(conn, run):
        talkers = [name for name in names if name in c["members"] and c["members"][name] != NO_ANSWER]
        for i, a in enumerate(talkers):
            for b in talkers[i + 1:]:
                real = c["members"][a].startswith(WITH) and c["members"][b].startswith(WITH)
                n = counted.setdefault((a, b, c["day"]), {"real": 0, "failed": 0})
                n["real" if real else "failed"] += 1
    all_days = days(conn, run)
    pairs = []
    for i, a in enumerate(names):
        for b in names[i + 1:]:
            per_day = []
            for k, day in enumerate(all_days):
                if alive[a][k]["no_data"] or alive[b][k]["no_data"]:
                    per_day.append({"day": day["day"], "no_data": True, "real": None, "failed": None})
                else:
                    n = counted.get((a, b, day["day"]), {"real": 0, "failed": 0})
                    per_day.append({"day": day["day"], "no_data": False} | n)
            pairs.append({"pair": [a, b], "name": f"{a} + {b}", "days": per_day})
    return {"pairs": pairs}


# --- 3. being ignored ---

def talk_endings(conn: sqlite3.Connection, run: Run) -> list[dict]:
    """Every finished talk of every member, oldest first: step, agent, detail, lines (said in that talk),
    start (the step of the agent's last "started" talk before it, None if not saved), by (that step's
    decided_by, "ai" if unknown)."""
    by = {(tick, name): who for tick, name, who in conn.execute(
        "SELECT tick, agent, decided_by FROM actions WHERE action = 'talk' AND tick >= 0 AND tick < ?",
        (run.latest_tick,))}
    endings: list[dict] = []
    last_start: dict[str, int] = {}
    for tick, name, kind, detail in conn.execute(
            "SELECT tick, agent, kind, detail FROM events WHERE action = 'talk' AND kind IN ('started', 'finished') "
            "AND tick >= 0 AND tick < ? ORDER BY id", (run.latest_tick,)):
        if kind == "started":
            for ending in endings[::-1]:                     # a new talk in the step its last one ended
                if ending["step"] != tick:
                    break
                if ending["agent"] == name:
                    ending["restarted"] = True
            last_start[name] = tick
            continue
        start = last_start.get(name)
        endings.append({"step": tick, "agent": name, "detail": detail, "start": start,
                        "by": by.get((start, name), "ai"), "restarted": False})
    for ending in endings:
        snapshot = ending["step"] + (0 if ending.pop("restarted") else 1)
        row = conn.execute("SELECT talk_lines FROM agent_state WHERE tick = ? AND agent = ?",
                           (snapshot, ending["agent"])).fetchone()
        ending["lines"] = row[0]
    return endings


def ignored(conn: sqlite3.Connection, run: Run) -> dict:
    """Per agent and day: talks (finished talks not started by a fallback), ignored (= no_answer +
    alone), other_failed ({silent, not_enough, said_too_little}), fallback (failed talks a fallback
    started). A talk belongs to the day of the step it ended in."""
    min_lines = run.settings["TALK_MIN_LINES"]

    def zero():
        return {"talks": 0, "ignored": 0, "no_answer": 0, "alone": 0,
                "other_failed": {"silent": 0, "not_enough": 0, "said_too_little": 0}, "fallback": 0}

    counts: dict = {}
    for e in talk_endings(conn, run):
        c = bump(counts, (e["agent"], step_day(run, e["step"])), zero)
        failed = not e["detail"].startswith(WITH)
        if e["by"] == "fallback":
            c["fallback"] += failed
            continue
        c["talks"] += 1
        if e["detail"] == NO_ANSWER:
            key = "no_answer" if e["lines"] >= 1 else "silent"
        elif e["detail"] == NOT_ENOUGH:
            key = "alone" if e["lines"] >= min_lines else "not_enough"
        elif e["detail"].startswith(TOO_LITTLE):
            key = "said_too_little"
        else:
            continue                                         # "with ...": a real conversation
        if key in ("no_answer", "alone"):
            c[key] += 1
            c["ignored"] += 1
        else:
            c["other_failed"][key] += 1

    def finish(c):
        return c | {"other_failed": dict(c["other_failed"])}
    return frame(conn, run, counts, zero, finish)


# --- 4. notes about others ---

def notes_about(conn: sqlite3.Connection, run: Run) -> dict:
    """{"agents": {writer: [one dict per day]}}: notes (all their notes), about ({every other agent:
    notes naming them})."""
    names = agent_names(conn)

    def zero(): return {"notes": 0, "about": {}}

    counts: dict = {}
    for tick, writer, text in conn.execute(
            "SELECT tick, agent, text FROM notes WHERE tick >= 0 AND tick < ? ORDER BY id", (run.latest_tick,)):
        c = bump(counts, (writer, step_day(run, tick)), zero)
        c["notes"] += 1
        for person in names_in(text, names, writer):
            c["about"][person] = c["about"].get(person, 0) + 1

    def finish(c): return {"notes": c["notes"], "about": dict(c["about"])}
    result = frame(conn, run, counts, zero, finish, with_family=False)
    for writer, per_day in result["agents"].items():
        for d in per_day:
            if not d["no_data"]:
                d["about"] = {other: d["about"].get(other, 0) for other in names if other != writer}
    return result


if __name__ == "__main__":
    import random
    import tempfile
    from pathlib import Path

    from sim import db, settings
    from sim.action import Action
    from sim.runfile import open_read_only
    from metrics.base import load_run
    from metrics.sample import agent, answer, make_run, play

    assert settings.TICK_SECONDS == 30 and settings.TALK_SECONDS == 600 and settings.TALK_MIN_LINES == 2
    NAMES = ["Ana", "Ben", "Vera", "Leo", "Mia"]
    MEASUREMENTS = [speech_matrix, conversations, ignored, notes_about]
    TALK = Action("talk")

    def scene(script, steps=25, places=None, start="2026-12-16 12:00:00", seconds=None, setup=None, conn=None):
        """A run through the real rules. script: {(step, name): Action, (Action, "fallback") or answer(...)};
        anything else is continue. places: {name: place} before snapshot 0 (the others stay at the house)."""
        conn = conn or db.connect(":memory:")

        def prepare(world):
            for name, place in (places or {}).items():
                agent(world, name).place = place
            if setup is not None:
                setup(world)
        world = make_run(conn, start=start, setup=prepare, seconds=seconds)
        play(conn, world, steps, lambda w, a, s: script.get((s, a.name)), seconds=seconds)
        return conn, load_run(conn), world

    def get(result, name, number=1):
        return result["agents"][name][number - 1]

    def pair(result, a, b, number=1):
        d = next(p for p in result["pairs"] if p["pair"] == [a, b])["days"][number - 1]
        return None if d["no_data"] else (d["real"], d["failed"])

    def check_json(conn, run):
        for measurement in MEASUREMENTS:
            json.dumps(measurement(conn, run))
        json.dumps(conversation_list(conn, run))
        json.dumps(talk_endings(conn, run))

    AWAY = {"Ben": "forest", "Vera": "forest", "Leo": "garden", "Mia": "north_bush"}

    # --- names ---
    assert names_in("Banana for ana and Ana's cat", NAMES) == {"Ana"}
    assert names_in("Banana bread", NAMES) == set()
    assert names_in("Ben and Mia, not me (Vera)", NAMES, own="Vera") == {"Ben", "Mia"}
    assert names_in("LEO! leonard", NAMES) == {"Leo"}

    # --- 1. speech matrix: heard by nobody, one and three people ---
    script = {(0, "Ana"): answer(say="nobody hears this"),          # Ana alone at the house
              (2, "Ben"): answer(Action("go", "house")),            # 45 s a tile: Ben reaches the house later
              (40, "Ana"): answer(say="hi Ben")}
    conn, run, _ = scene(script, steps=60, places=AWAY)
    # Ben walks from the forest (18 tiles, 810 s = 27 steps): he is at the house before Ana's second line
    arrived = conn.execute("SELECT MIN(tick) FROM agent_state WHERE agent = 'Ben' AND place = 'house'").fetchone()[0]
    assert arrived is not None and arrived <= 40, arrived                  # he is there before step 40
    m = speech_matrix(conn, run)
    assert "family" not in m
    ana = get(m, "Ana")
    assert (ana["lines"], ana["unheard"]) == (2, 1)
    assert ana["heard_by"] == {"Ben": 1, "Vera": 0, "Leo": 0, "Mia": 0}
    assert get(m, "Ben")["heard_by"]["Ana"] == 0 and get(m, "Ben")["lines"] == 0

    # three listeners: everyone at the house but Mia; Mia elsewhere
    conn, run, _ = scene({(0, "Ana"): answer(say="dinner!"), (1, "Ben"): answer(say="coming"),
                          (2, "Ana"): answer(say="now")}, steps=5, places={"Mia": "forest"})
    ana = get(speech_matrix(conn, run), "Ana")
    assert (ana["lines"], ana["unheard"]) == (2, 0)                        # each line counts once here
    assert ana["heard_by"] == {"Ben": 2, "Vera": 2, "Leo": 2, "Mia": 0}
    assert get(speech_matrix(conn, run), "Ben")["heard_by"] == {"Ana": 1, "Vera": 1, "Leo": 1, "Mia": 0}
    check_json(conn, run)

    # --- 2./3. conversations and being ignored, through the real talk rules (20 steps of 30 s) ---
    def talk_scene(lines: dict[str, list[int]], start_steps: dict[str, int], steps=25, places=None, by=None):
        """Each name in start_steps starts a talk at that step (by[name] = "fallback" for a fallback) and
        says a line at each step in lines[name]."""
        script = {}
        for name, s in start_steps.items():
            script[(s, name)] = answer(TALK, by=(by or {}).get(name, "ai"))
        for name, at in lines.items():
            for s in at:
                old = script.get((s, name))
                script[(s, name)] = answer(old.action if old else None, say=f"line {s}",
                                           by=old.decided_by if old else "ai")
        return scene(script, steps=steps, places=places)

    # a real conversation of two: Ana and Ben at the house, 2 lines each; the others away
    conn, run, _ = talk_scene({"Ana": [0, 3], "Ben": [1, 4]}, {"Ana": 0, "Ben": 1}, places=AWAY | {"Ben": "house"})
    c = conversation_list(conn, run)
    assert len(c) == 1 and c[0]["members"] == {"Ana": "with Ben", "Ben": "with Ana"} and c[0]["place"] == "house"
    assert c[0]["step"] == 19                                              # Ana: 20 steps of 30 s
    assert pair(conversations(conn, run), "Ana", "Ben") == (1, 0)
    assert pair(conversations(conn, run), "Ana", "Vera") == (0, 0)
    assert get(ignored(conn, run), "Ana")["ignored"] == 0 and get(ignored(conn, run), "Ana")["talks"] == 1
    assert [e["lines"] for e in talk_endings(conn, run)] == [2, 2]

    # three: Ana, Ben, Vera say 2 lines each -> real for every pair; then Vera says only 1
    for vera_lines, expected in (([2, 5], (1, 0)), ([2], (0, 1))):
        conn, run, _ = talk_scene({"Ana": [0, 3], "Ben": [1, 4], "Vera": vera_lines}, {"Ana": 0, "Ben": 1, "Vera": 2},
                                  places={"Leo": "garden", "Mia": "garden"})
        result = conversations(conn, run)
        assert pair(result, "Ana", "Ben") == (1, 0)
        assert pair(result, "Ana", "Vera") == expected and pair(result, "Ben", "Vera") == expected
        r = ignored(conn, run)
        assert get(r, "Vera")["ignored"] == 0                              # said too little: never ignored
        assert get(r, "Vera")["other_failed"]["said_too_little"] == (expected == (0, 1))
        check_json(conn, run)

    # "not enough was said": Ana says 2 lines, Ben 1 -> Ana is ignored (alone), Ben's is another failure
    conn, run, _ = talk_scene({"Ana": [0, 3], "Ben": [1]}, {"Ana": 0, "Ben": 1}, places=AWAY | {"Ben": "house"})
    assert {e["agent"]: e["detail"] for e in talk_endings(conn, run)} == {"Ana": NOT_ENOUGH, "Ben": NOT_ENOUGH}
    assert pair(conversations(conn, run), "Ana", "Ben") == (0, 1)
    r = ignored(conn, run)
    assert (get(r, "Ana")["ignored"], get(r, "Ana")["alone"]) == (1, 1)
    assert get(r, "Ben")["ignored"] == 0 and get(r, "Ben")["other_failed"]["not_enough"] == 1
    assert r["family"][0]["ignored"] == 1 and r["family"][0]["other_failed"]["not_enough"] == 1

    # "no answer": Ana talks with Ben there, but Ben never joins; with a line, and silent
    for lines, key in (([0], "no_answer"), ([], "silent")):
        conn, run, _ = talk_scene({"Ana": lines}, {"Ana": 0}, places=AWAY | {"Ben": "house"})
        assert talk_endings(conn, run)[0]["detail"] == NO_ANSWER
        assert all(pair(conversations(conn, run), "Ana", other) == (0, 0) for other in NAMES[1:])   # no pair
        a = get(ignored(conn, run), "Ana")
        assert a["ignored"] == (key == "no_answer") and (a[key] if key == "no_answer" else a["other_failed"][key]) == 1

    # a talk started by a fallback: not ignored, counted as fallback
    conn, run, _ = talk_scene({"Ana": [0, 3]}, {"Ana": 0}, places=AWAY | {"Ben": "house"}, by={"Ana": "fallback"})
    a = get(ignored(conn, run), "Ana")
    assert (a["ignored"], a["talks"], a["fallback"]) == (0, 0, 1)

    # two conversations at different places in the same step: Ana+Ben at the house, Leo+Mia in the forest
    conn, run, _ = talk_scene({"Ana": [0, 3], "Ben": [0, 4], "Leo": [0, 3], "Mia": [0, 4]},
                              {"Ana": 0, "Ben": 0, "Leo": 0, "Mia": 0},
                              places={"Vera": "garden", "Leo": "forest", "Mia": "forest"})
    c = conversation_list(conn, run)
    assert len(c) == 2 and {x["place"] for x in c} == {"house", "forest"} and c[0]["step"] == c[1]["step"]
    result = conversations(conn, run)
    assert pair(result, "Ana", "Ben") == (1, 0) and pair(result, "Leo", "Mia") == (1, 0)
    assert pair(result, "Ana", "Leo") == (0, 0) and pair(result, "Ben", "Mia") == (0, 0)

    # talk_lines: Ana finishes "not enough was said" in step 19; Ben (later in the order) starts a new talk
    # in that same step and says a line: snapshot 20 shows his new talk's 1, his ended talk had 2 lines
    script = {(0, "Ana"): answer(TALK, say="a"), (1, "Ben"): answer(TALK, say="b1"), (2, "Ben"): answer(say="b2"),
              (19, "Ben"): answer(TALK, say="again")}
    conn, run, world = scene(script, steps=22, places=AWAY | {"Ben": "house"})
    endings = {e["agent"]: e for e in talk_endings(conn, run)}
    assert endings["Ben"]["step"] == 19 and endings["Ben"]["detail"] == NOT_ENOUGH
    assert conn.execute("SELECT talk_lines FROM agent_state WHERE tick = 20 AND agent = 'Ben'").fetchone()[0] == 1
    assert endings["Ben"]["lines"] == 2 and endings["Ana"]["lines"] == 1
    r = ignored(conn, run)
    assert get(r, "Ben")["alone"] == 1 and get(r, "Ana")["other_failed"]["not_enough"] == 1
    # without the new talk, snapshot N+1 is used: the same 2
    del script[(19, "Ben")]
    conn, run, _ = scene(script, steps=22, places=AWAY | {"Ben": "house"})
    assert {e["agent"]: e["lines"] for e in talk_endings(conn, run)} == {"Ana": 1, "Ben": 2}
    check_json(conn, run)

    # --- 4. notes about others ---
    notes = {(0, "Ana"): answer(remember="Ben and Mia were late"), (1, "Ana"): answer(remember="ana is me, Banana"),
             (2, "Ana"): answer(remember="Ben's axe"), (0, "Leo"): answer(remember="leo, LEO")}
    conn, run, _ = scene(notes, steps=4)
    n = notes_about(conn, run)
    assert get(n, "Ana") == {"day": 1, "no_data": False, "notes": 3,
                             "about": {"Ben": 2, "Vera": 0, "Leo": 0, "Mia": 1}}
    assert get(n, "Leo")["about"] == {"Ana": 0, "Ben": 0, "Vera": 0, "Mia": 0} and "family" not in n
    check_json(conn, run)

    # --- the sum of what a speaker's listeners heard = the length of their listeners lists ---
    rng = random.Random(11)
    PLACES_ = ["house", "forest", "garden"]

    def chatter(world, a, s):
        r = rng.random()
        if r < 0.1:
            return answer(Action("go", rng.choice(PLACES_)))
        if r < 0.2:
            return answer(TALK, say="talk?")
        if r < 0.5:
            return answer(say=f"word {s}", remember=rng.choice(["Ben", "ana", "nothing", "Mia and Leo"]))
        return None

    conn = db.connect(":memory:")
    world = make_run(conn, start="2026-12-16 07:00:00")
    play(conn, world, 300, chatter)                          # 07:00 .. 09:30: two days
    run = load_run(conn)
    m = speech_matrix(conn, run)
    for name in NAMES:
        for number in (1, 2):
            heard = sum(v for v in get(m, name, number)["heard_by"].values())
            rows = [(t, json.loads(l)) for t, l in conn.execute(
                "SELECT tick, listeners FROM messages WHERE speaker = ? AND tick < ?", (name, run.latest_tick))]
            total = sum(len(l) for t, l in rows if step_day(run, t) == number)
            assert heard == total, (name, number, heard, total)
            assert get(m, name, number)["lines"] == sum(1 for t, _ in rows if step_day(run, t) == number)
    check_json(conn, run)

    # --- day edges, "no data", a start at 23:45, another TICK_SECONDS ---
    # from 07:50: Ana and Ben talk from step 0, ending in step 19 (08:00 - 07:50 = 20 steps: day 2)
    script = {(0, "Ana"): answer(TALK, say="a1"), (1, "Ben"): answer(TALK, say="b1"), (3, "Ana"): answer(say="a2"),
              (4, "Ben"): answer(say="b2")}

    def mia_dead(world):
        agent(world, "Mia").dead = True                      # dead the whole run: no data every day

    conn, run, _ = scene(script, steps=30, places=AWAY | {"Ben": "house"}, start="2026-12-16 07:50:30", setup=mia_dead)
    # 07:50:30 + 19 steps = 08:00:00: the talk ends in the first step of day 2
    assert step_day(run, 19) == 2 and step_day(run, 18) == 1
    result = conversations(conn, run)
    assert pair(result, "Ana", "Ben", 1) == (0, 0) and pair(result, "Ana", "Ben", 2) == (1, 0)
    assert pair(result, "Ana", "Mia", 1) is None and pair(result, "Ana", "Mia", 2) is None
    assert get(speech_matrix(conn, run), "Ana", 1)["lines"] == 2 and get(speech_matrix(conn, run), "Ana", 1)["heard_by"]["Mia"] is None
    for measurement in (speech_matrix, ignored, notes_about):
        mia = get(measurement(conn, run), "Mia", 1)
        assert mia["no_data"] and all(v is None for k, v in mia.items() if k not in ("day", "no_data")), mia
    check_json(conn, run)

    # a start at 23:45, 60 s ticks: a talk that ends at 08:00 belongs to day 2
    # step N starts at 23:45 + N min: step 486 = 07:51, and a talk of 10 steps (486 .. 495) ends in step 495 = 08:00
    script = {(486, "Ana"): answer(TALK, say="a1"), (487, "Ben"): answer(TALK, say="b1"),
              (488, "Ana"): answer(say="a2"), (489, "Ben"): answer(say="b2"), (0, "Ben"): answer(remember="Ana")}
    conn, run, _ = scene(script, steps=500, places=AWAY | {"Ben": "house"}, start="2026-12-16 23:45:00", seconds=60)
    assert run.tick_seconds == 60 and len(days(conn, run)) == 2
    c = conversation_list(conn, run)
    assert len(c) == 1, c
    assert (c[0]["step"], c[0]["time"], c[0]["day"]) == (495, "2026-12-17 08:00:00", 2), c
    assert pair(conversations(conn, run), "Ana", "Ben", 2) == (1, 0)
    assert get(notes_about(conn, run), "Ben", 1)["about"]["Ana"] == 1
    check_json(conn, run)

    # more steps saved after load_run change nothing; a new load sees them
    conn, run, world = scene({(0, "Ana"): answer(TALK, say="x"), (1, "Ben"): answer(TALK, say="y")},
                             steps=10, places=AWAY | {"Ben": "house"})
    before = [m(conn, run) for m in MEASUREMENTS] + [conversation_list(conn, run)]
    play(conn, world, 15, lambda w, a, s: answer(say="z", remember="Ben") if a.name == "Ana" else None)
    assert [m(conn, run) for m in MEASUREMENTS] + [conversation_list(conn, run)] == before
    newer = load_run(conn)
    assert len(conversation_list(conn, newer)) == 1 and get(notes_about(conn, newer), "Ana")["about"]["Ben"] == 15

    # an old file without the give columns, read-only: works, the file is unchanged
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / "run1.db"
        writer = db.connect(str(path))
        scene({(0, "Ana"): answer(TALK, say="a1", remember="Ben!"), (1, "Ben"): answer(TALK, say="b1"),
               (3, "Ana"): answer(say="a2"), (4, "Ben"): answer(say="b2")}, places=AWAY | {"Ben": "house"}, conn=writer)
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
        assert pair(results[1], "Ana", "Ben") == (1, 0) and get(results[3], "Ana")["about"]["Ben"] == 1
        assert get(results[0], "Ana")["heard_by"]["Ben"] == 2
        assert path.read_bytes() == before

    print("all relationships tests passed")
