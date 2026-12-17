"""Do daily habits form? Per agent and analysis day (5.2d).

Every step has one activity (personality.step_activities): a category of personality.CATEGORIES, or
"sleeping" (asleep and alive), or "dead". A step belongs to the village clock hour it starts in.

1. hourly_activity: per clock hour, the steps per activity and the main activity: the one with the
   most steps, a tie going to the first in ACTIVITIES. main is None for an hour the agent was dead
   in all its saved steps. covered: the whole hour lies inside the saved steps (not before the run's
   start, not after the newest snapshot) and the agent was alive in all of them.
2. similarity: for each pair of neighbouring days, how many of the hours SIMILAR_FROM_HOUR to
   SIMILAR_TO_HOUR have the same main activity on both days. Only hours covered on both days are
   compared. "no data" if the agent was dead the whole of one of the two days. The family adds up
   the agents' hours.
3. sleep: a sleep is a row of steps after which the agent is asleep and alive. It starts when its
   first step starts (when the agent chose sleep or collapsed) and ends when the first step after
   it starts (when the agent chose wake), or it is still going, or the agent died asleep.
   The night of day d goes from NIGHT_FROM_HOUR on day d (or the run's start, if that is later) to
   the next 08:00. Its sleeps: every sleep not ended before NIGHT_FROM_HOUR that starts before that
   08:00 (one already going at 18:00 counts with its real start; one started before 08:00 counts to
   its real end, also after 08:00). A nap in the day is no part of any night.
   status: "slept" (at least one sleep), "no_sleep" (alive and awake through the whole night),
   "died" (died without sleeping in it), "not_started" (the saved steps don't reach the night yet),
   "unfinished" (the night has begun, isn't over, and no sleep yet).
   so_far: the agent woke up, but the night isn't over: they may sleep again, so the times may change.
4. first_task: the first "started" event of a working action, not decided by a fallback, from the
   moment the night before ended (day 1: the run's start; a night without sleep: 08:00) to the moment
   this day's night ended (its last wake-up; no wake-up: the next 08:00). So a task belongs to the
   morning it happens on, and never to two days: waking at 06:00 and picking at 06:20 is the next
   day's first task. A night not over yet means the next day doesn't exist yet: nothing is shown for it.

Same rules as personality.py: (conn, run), only steps before run.latest_tick, plain data, no printing,
"no data" only for an agent dead that whole day, None when there is nothing to count or divide by.
hourly_activity, sleep and first_task have no family: {"agents": {...}} only.
Tests: python -m metrics.routines
"""
import sqlite3
from datetime import datetime, time, timedelta

from sim.clock import TIME_FORMAT
from metrics.base import DAY_START_HOUR, Run, agent_names, days, step_day, tick_time
from metrics.frame import bump, frame, share
from metrics.personality import CATEGORIES, CATEGORY_OF, step_activities

NIGHT_FROM_HOUR = 18         # a night starts at 18:00 (on the clock; between DAY_START_HOUR and 24)
SIMILAR_FROM_HOUR = 8        # routine similarity compares the hours 08:00 ...
SIMILAR_TO_HOUR = 22         # ... up to 22:00 (the last one compared is 21:00-22:00)

ACTIVITIES = (*CATEGORIES, "sleeping")       # also the order that breaks a tie
HOUR = timedelta(hours=1)
NIGHT_KEYS = ("status", "fell_asleep", "woke_up", "so_far", "ended", "hours_asleep",
              "woke_during_night", "collapsed", "sleeps")
TASK_KEYS = ("action", "time", "step", "from", "until")


def _text(moment: datetime | None) -> str | None:
    return None if moment is None else moment.strftime(TIME_FORMAT)


def _hours(start: datetime, end: datetime) -> float:
    return (end - start).total_seconds() / 3600


def day_start(run: Run, day: int) -> datetime:
    """The 08:00 that starts analysis day `day` (day 1: the 08:00 at or before the run's start)."""
    first = (run.start - timedelta(hours=DAY_START_HOUR)).date()     # the same shift as base.step_day
    return datetime.combine(first + timedelta(days=day - 1), time(DAY_START_HOUR))


def _activities(conn: sqlite3.Connection, run: Run) -> dict[str, list[str]]:
    """Per agent, the activity of every step: list index = step number."""
    per_agent: dict[str, list] = {name: [None] * run.latest_tick for name in agent_names(conn)}
    for step, name, activity in step_activities(conn, run):
        per_agent[name][step] = activity
    return per_agent


# --- 1. hourly activity ---

def _hour(run: Run, start: datetime, h: dict, saved_until: datetime) -> dict:
    alive = sum(h["steps"].values())
    return {
        "hour": start.hour,
        "start": start.strftime(TIME_FORMAT),
        "steps": dict(h["steps"]),
        "dead_steps": h["dead_steps"],
        # max() returns the first of equal ones: a tie goes to the first in ACTIVITIES
        "main": max(ACTIVITIES, key=lambda activity: h["steps"][activity]) if alive else None,
        "covered": start >= run.start and start + HOUR <= saved_until and h["dead_steps"] == 0,
    }


def hourly_activity(conn: sqlite3.Connection, run: Run) -> dict:
    """Per agent and day: hours, one dict per clock hour with at least one saved step, in order
    (08:00 first): hour (0-23), start, steps ({activity: steps}), dead_steps, main, covered."""
    def zero(): return {"hours": {}}

    saved_until = tick_time(run, run.latest_tick)
    hour_of = [tick_time(run, s).replace(minute=0, second=0, microsecond=0) for s in range(run.latest_tick)]
    day_of = [step_day(run, s) for s in range(run.latest_tick)]
    counts: dict = {}
    for name, per_step in _activities(conn, run).items():
        for s, activity in enumerate(per_step):
            c = bump(counts, (name, day_of[s]), zero)
            h = c["hours"].setdefault(hour_of[s], {"steps": dict.fromkeys(ACTIVITIES, 0), "dead_steps": 0})
            if activity == "dead":
                h["dead_steps"] += 1
            else:
                h["steps"][activity] += 1

    def finish(c):
        return {"hours": [_hour(run, start, h, saved_until) for start, h in c["hours"].items()]}
    return frame(conn, run, counts, zero, finish, with_family=False)


# --- 2. routine similarity ---

def similarity(conn: sqlite3.Connection, run: Run) -> dict:
    """{"agents": {name: [one dict per pair]}, "family": [one dict per pair]}; a pair dict: days
    ([d, d+1]), no_data, same, compared, share (same / compared), hours (the compared ones:
    {"hour", "first", "second"} main activities). Empty lists with fewer than two days."""
    hourly = hourly_activity(conn, run)["agents"]
    numbers = [d["day"] for d in days(conn, run)]
    agents: dict[str, list[dict]] = {name: [] for name in hourly}
    family: list[dict] = []
    for i in range(len(numbers) - 1):
        pair = [numbers[i], numbers[i + 1]]
        same_total = compared_total = 0
        any_data = False
        for name, per_day in hourly.items():
            first, second = per_day[i], per_day[i + 1]
            if first["no_data"] or second["no_data"]:
                agents[name].append({"days": pair, "no_data": True, "same": None, "compared": None,
                                     "share": None, "hours": None})
                continue
            any_data = True
            a = {h["hour"]: h["main"] for h in first["hours"] if h["covered"]}
            b = {h["hour"]: h["main"] for h in second["hours"] if h["covered"]}
            hours = [{"hour": hour, "first": a[hour], "second": b[hour]}
                     for hour in range(SIMILAR_FROM_HOUR, SIMILAR_TO_HOUR) if hour in a and hour in b]
            same = sum(h["first"] == h["second"] for h in hours)
            agents[name].append({"days": pair, "no_data": False, "same": same, "compared": len(hours),
                                 "share": share(same, len(hours)), "hours": hours})
            same_total += same
            compared_total += len(hours)
        if any_data:
            family.append({"days": pair, "no_data": False, "same": same_total, "compared": compared_total,
                           "share": share(same_total, compared_total)})
        else:
            family.append({"days": pair, "no_data": True, "same": None, "compared": None, "share": None})
    return {"agents": agents, "family": family}


# --- 3. sleep ---

def _sleeps(run: Run, per_step: list[str], collapses: set[int]) -> list[dict]:
    """One agent's sleeps, oldest first: start, end (datetimes; for ended "ongoing" the newest
    snapshot, for "died" the start of the step the agent died in), ended, collapsed."""
    sleeps: list[dict] = []
    s, n = 0, len(per_step)
    while s < n:
        if per_step[s] != "sleeping":
            s += 1
            continue
        first = s
        while s < n and per_step[s] == "sleeping":
            s += 1
        sleeps.append({"start": tick_time(run, first), "end": tick_time(run, s),
                       "ended": "ongoing" if s == n else ("died" if per_step[s] == "dead" else "woke"),
                       "collapsed": first in collapses})
    return sleeps


def _night(run: Run, day: int, sleeps: list[dict], death: datetime | None) -> dict:
    """The night of `day`, with datetimes (see the top of this file)."""
    begins = max(day_start(run, day) + timedelta(hours=NIGHT_FROM_HOUR - DAY_START_HOUR), run.start)
    ends = day_start(run, day) + timedelta(days=1)
    saved_until = tick_time(run, run.latest_tick)
    over = saved_until >= ends
    mine = [x for x in sleeps if x["end"] > begins and x["start"] < ends]
    night = dict.fromkeys(NIGHT_KEYS) | {"so_far": False, "sleeps": mine}
    if mine:
        last = mine[-1]
        woke = last["ended"] == "woke"
        night |= {"status": "slept", "fell_asleep": mine[0]["start"],
                  "woke_up": last["end"] if woke else None,
                  "so_far": woke and not over and death is None,   # awake and alive now: may sleep again
                  "ended": last["ended"],
                  "hours_asleep": sum(_hours(x["start"], x["end"]) for x in mine),
                  "woke_during_night": len(mine) - 1, "collapsed": mine[0]["collapsed"]}
    elif death is not None and death < ends:
        night["status"] = "died"
    elif saved_until <= begins:
        night["status"] = "not_started"
    elif not over:
        night["status"] = "unfinished"
    else:
        night |= {"status": "no_sleep", "hours_asleep": 0.0, "woke_during_night": 0, "collapsed": False}
    return night


def _nights(conn: sqlite3.Connection, run: Run) -> dict[str, dict[int, dict]]:
    """Per agent, per day of days(): the night, with datetimes."""
    collapses: dict[str, set[int]] = {}
    for tick, name in conn.execute(
            "SELECT tick, agent FROM events WHERE kind = 'collapsed' AND tick >= 0 AND tick < ?",
            (run.latest_tick,)):
        collapses.setdefault(name, set()).add(tick)
    numbers = [d["day"] for d in days(conn, run)]
    result: dict[str, dict[int, dict]] = {}
    for name, per_step in _activities(conn, run).items():
        sleeps = _sleeps(run, per_step, collapses.get(name, set()))
        dead_step = next((s for s, activity in enumerate(per_step) if activity == "dead"), None)
        death = None if dead_step is None else tick_time(run, dead_step)
        result[name] = {d: _night(run, d, sleeps, death) for d in numbers}
    return result


def _public_night(night: dict) -> dict:
    """A night as plain data: times as text, sleeps as dicts (end None unless the agent woke)."""
    return night | {
        "fell_asleep": _text(night["fell_asleep"]),
        "woke_up": _text(night["woke_up"]),
        "sleeps": [{"start": _text(x["start"]), "end": _text(x["end"]) if x["ended"] == "woke" else None,
                    "hours": _hours(x["start"], x["end"]), "ended": x["ended"], "collapsed": x["collapsed"]}
                   for x in night["sleeps"]],
    }


def sleep(conn: sqlite3.Connection, run: Run) -> dict:
    """Per agent and day, its night: status, fell_asleep, woke_up (None if still asleep, died asleep,
    or no sleep), so_far, ended ("woke", "ongoing", "died"), hours_asleep (the sleeps' lengths added up;
    so far for "ongoing", until death for "died"), woke_during_night (sleeps - 1), collapsed (the first
    sleep was a collapse), sleeps ({start, end, hours, ended, collapsed}). Values that don't apply are None."""
    counts = {(name, d): _public_night(night)
              for name, per_day in _nights(conn, run).items() for d, night in per_day.items()}
    return frame(conn, run, counts, lambda: dict.fromkeys(NIGHT_KEYS), dict, with_family=False)


# --- 4. first task ---

def _search_from(run: Run, day: int, previous: dict | None) -> datetime | None:
    """Where the search for day `day`'s first task starts: where the night before ended.
    None: that night's last sleep hasn't ended (still asleep, or died asleep)."""
    if day == 1:
        return run.start
    if previous is None or previous["status"] != "slept":
        return day_start(run, day)                       # no sleep that night: from 08:00
    return previous["woke_up"]


def first_task(conn: sqlite3.Connection, run: Run) -> dict:
    """Per agent and day: action, time and step of the first task (all None if there was none),
    from and until: the times searched between."""
    fallbacks = {(tick, name) for tick, name in conn.execute(
        "SELECT tick, agent FROM actions WHERE decided_by = 'fallback' AND tick >= 0 AND tick < ?",
        (run.latest_tick,))}
    starts: dict[str, list[tuple[int, str]]] = {}        # agent -> (step, action), oldest first
    for tick, name, action in conn.execute(
            "SELECT tick, agent, action FROM events WHERE kind = 'started' AND tick >= 0 AND tick < ? "
            "ORDER BY id", (run.latest_tick,)):
        if CATEGORY_OF.get(action) == "working" and (tick, name) not in fallbacks:
            starts.setdefault(name, []).append((tick, action))

    counts: dict = {}
    for name, per_day in _nights(conn, run).items():
        for d, night in per_day.items():
            begin = _search_from(run, d, per_day.get(d - 1))
            until = night["woke_up"] or day_start(run, d) + timedelta(days=1)
            found = None
            if begin is not None:
                found = next(((step, action) for step, action in starts.get(name, [])
                              if begin <= tick_time(run, step) < until), None)
            counts[(name, d)] = {
                "action": found[1] if found else None,
                "time": _text(tick_time(run, found[0])) if found else None,
                "step": found[0] if found else None,
                "from": _text(begin), "until": _text(until),
            }
    return frame(conn, run, counts, lambda: dict.fromkeys(TASK_KEYS), dict, with_family=False)


if __name__ == "__main__":
    import json
    import math
    import random
    import tempfile
    from pathlib import Path

    from sim import db, settings
    from sim.action import Action
    from sim.runfile import open_read_only
    from metrics.base import load_run
    from metrics.personality import category, time_profile
    from metrics.sample import add_steps, make_run, play

    assert settings.TICK_SECONDS == 30, "the 30 s runs below assume it"
    NAMES = ["Ana", "Ben", "Vera", "Leo", "Mia"]
    MEASUREMENTS = [hourly_activity, similarity, sleep, first_task]
    ACTION_OF = {"W": "pick", "P": "pick", "F": "pick", "G": "go", "T": "talk", "R": "rest", "E": "eat", "V": "give"}

    def timeline(spec: str, start: datetime):
        """"08:00 W, 22:10 z, 06:00 ." -> letter_at(moment). Each time is the next one on the clock
        after the one before it (06:00 after 22:10 is the next morning). Before the first: "."
        Letters: . idle, W working (pick in progress), P a pick started here (decided by the agent),
        F a pick started here by a fallback, G walking, T talking, R resting, E eating, V giving,
        z asleep, Z asleep after a collapse here, x dead."""
        points, t = [], start
        for part in spec.split(","):
            clock, letter = part.split()
            hour, minute = map(int, clock.split(":"))
            moment = t.replace(hour=hour, minute=minute, second=0)
            if moment < t:
                moment += timedelta(days=1)
            points.append((moment, letter))
            t = moment

        def letter_at(moment: datetime) -> str:
            letter = "."
            for point, value in points:
                if point > moment:
                    break
                letter = value
            return letter
        return letter_at

    def built(specs: dict[str, str], steps: int, start="2026-12-16 08:00:00", seconds=600, path=None):
        """A run whose agents follow their timelines; returns conn, run, world, fill (for add_steps).
        A P or F saves a decision and a "started" pick event in the step it begins; a Z a "collapsed" event."""
        conn = db.connect(path or ":memory:")
        t0 = datetime.fromisoformat(start)
        plans = {name: timeline(spec, t0) for name, spec in specs.items()}
        previous: dict[str, str] = {}

        def fill(world, log):
            moment = t0 + timedelta(seconds=log.step * seconds)      # when the step starts
            for a in world.agents:
                letter = plans[a.name](moment) if a.name in plans else "."
                new = previous.get(a.name) != letter
                previous[a.name] = letter
                a.dead = letter == "x"
                a.asleep = letter in ("z", "Z")
                a.current = Action(ACTION_OF[letter]) if letter in ACTION_OF else None
                if new and letter in ("P", "F"):
                    log.decide(a.name, "pick", "north_bush", by="fallback" if letter == "F" else "ai")
                    log.event(a.name, "started", "pick", f"{seconds} s")
                if new and letter == "Z":
                    log.event(a.name, "collapsed", "")
        world = make_run(conn, start=start, steps=steps, fill=fill, seconds=seconds)
        return conn, load_run(conn), world, fill

    def steps_of(hours: float, seconds=600) -> int:
        return round(hours * 3600 / seconds)

    def get(result, name, number=1):
        return result["agents"][name][number - 1]

    def check_json(conn, run):
        for measurement in MEASUREMENTS:
            json.dumps(measurement(conn, run))

    # --- 1. hourly activity: main activity, a tie, partly covered hours, sleep and work in one hour ---
    conn, run, _, _ = built({
        "Ana": "08:30 W, 09:00 R, 09:30 W, 10:00 G",     # 09:00: 3 resting, then 3 working: a tie
        "Ben": "08:30 ., 09:00 W, 09:40 z",              # 09:00: 4 working, 2 asleep
        "Leo": "08:30 W, 10:20 x",                       # dies 10:20
    }, steps=steps_of(3 + 50 / 60), start="2026-12-16 08:30:00")   # 08:30 .. 12:20
    result = hourly_activity(conn, run)
    assert "family" not in result
    ana = {h["hour"]: h for h in get(result, "Ana")["hours"]}
    assert list(ana) == [8, 9, 10, 11, 12]
    assert ana[8]["steps"]["working"] == 3 and ana[8]["main"] == "working" and not ana[8]["covered"]   # before the start
    assert ana[9]["steps"]["resting"] == 3 and ana[9]["steps"]["working"] == 3
    assert ana[9]["main"] == "working" and ana[9]["covered"]          # the tie goes to the first in ACTIVITIES
    assert ana[10]["main"] == "walking" and ana[10]["covered"] and ana[11]["covered"]
    assert ana[12]["steps"]["walking"] == 2 and ana[12]["main"] == "walking" and not ana[12]["covered"]  # newest
    assert ana[10]["start"] == "2026-12-16 10:00:00" and ana[10]["dead_steps"] == 0
    ben = {h["hour"]: h for h in get(result, "Ben")["hours"]}
    assert ben[8]["main"] == "idle"
    assert (ben[9]["steps"]["working"], ben[9]["steps"]["sleeping"], ben[9]["main"]) == (4, 2, "working")
    assert ben[10]["main"] == "sleeping" and ben[10]["covered"]
    leo = {h["hour"]: h for h in get(result, "Leo")["hours"]}
    assert (leo[10]["steps"]["working"], leo[10]["dead_steps"], leo[10]["main"]) == (2, 4, "working")
    assert not leo[10]["covered"]                                    # dead in part of it
    assert leo[11]["main"] is None and leo[11]["dead_steps"] == 6 and not leo[11]["covered"]
    assert leo[12]["main"] is None
    check_json(conn, run)

    # the run's own TICK_SECONDS: 30 s, 120 steps an hour
    conn, run, _, _ = built({"Ana": "08:00 W, 08:30 R"}, steps=240, seconds=30)
    ana = {h["hour"]: h for h in get(hourly_activity(conn, run), "Ana")["hours"]}
    assert (ana[8]["steps"]["working"], ana[8]["steps"]["resting"], ana[8]["main"]) == (60, 60, "working")
    assert ana[9]["main"] == "resting" and ana[9]["covered"] and ana[8]["covered"]

    # --- time_profile gives the same as before step_activities was taken out of it ---
    def old_time_profile(conn, run):
        """time_profile as it was in 5.2c, word for word, to compare with."""
        def zero(): return {"awake_steps": 0, "steps": {name: 0 for name in CATEGORIES}}

        finished = {}
        for tick, name, action in conn.execute(
                "SELECT tick, agent, action FROM events WHERE kind = 'finished' AND tick < ? ORDER BY id",
                (run.latest_tick,)):
            finished[(tick, name)] = action
        counts = {}
        for tick, name, asleep, dead, current in conn.execute(
                "SELECT tick, agent, asleep, dead, current_action FROM agent_state "
                "WHERE tick BETWEEN 1 AND ? ORDER BY tick", (run.latest_tick,)):
            if asleep or dead:
                continue
            step = tick - 1
            action = current if current is not None else finished.get((step, name))
            c = bump(counts, (name, step_day(run, step)), zero)
            c["awake_steps"] += 1
            c["steps"][category(action, step)] += 1

        def finish(c):
            return {"awake_steps": c["awake_steps"], "steps": dict(c["steps"]),
                    "shares": {name: share(n, c["awake_steps"]) for name, n in c["steps"].items()}}
        return frame(conn, run, counts, zero, finish)

    rng = random.Random(5)
    CHOICES = [Action("go", "forest"), Action("go", "house"), Action("pick"), Action("rest"), Action("talk"),
               Action("eat", "berries"), Action("sleep"), Action("wake"), Action("sleep")]

    def random_choice(world, a, step_number):
        return None if rng.random() < 0.6 else rng.choice(CHOICES)

    conn = db.connect(":memory:")
    world = make_run(conn, start="2026-12-16 07:00:00",
                     setup=lambda w: [a.carrying.add("berries", 3) for a in w.agents])
    play(conn, world, 400, random_choice)                    # 07:00 .. 10:20: two days
    run = load_run(conn)
    assert time_profile(conn, run) == old_time_profile(conn, run)
    sleeping = sum(1 for _, _, activity in step_activities(conn, run) if activity == "sleeping")
    asleep_rows = conn.execute("SELECT COUNT(*) FROM agent_state WHERE tick BETWEEN 1 AND ? "
                               "AND asleep = 1 AND dead = 0", (run.latest_tick,)).fetchone()[0]
    assert sleeping == asleep_rows > 0                       # the random run did sleep
    assert len(list(step_activities(conn, run))) == 5 * run.latest_tick

    # --- 2. similarity: three days ---
    DAILY = "08:00 W, 12:00 R, 14:00 W, 22:00 z, 06:00 ."
    conn, run, _, _ = built({
        "Ana": ", ".join([DAILY] * 3),                                       # the same every day
        "Ben": "08:00 W, 22:00 z, 08:00 R, 22:00 z, 08:00 W, 22:00 z",       # working, resting, working
        "Vera": "08:00 W, 22:00 z, 08:00 W, 12:00 R, 22:00 z, 08:00 W, 22:00 z",   # day 2 differs from 12:00
        "Leo": "08:00 W, 22:00 z, 08:00 W, 22:00 z, 08:00 W, 12:20 x",       # dies on day 3 at 12:20
        "Mia": "08:00 W, 22:00 z, 07:50 x",                                  # dies at the end of day 1
    }, steps=steps_of(72))
    result = similarity(conn, run)
    def cell(name, i):
        p = (result["family"] if name == "family" else result["agents"][name])[i]
        return p["same"], p["compared"], p["share"]

    assert [p["days"] for p in result["family"]] == [[1, 2], [2, 3]]
    assert cell("Ana", 0) == cell("Ana", 1) == (14, 14, 1.0)                 # identical days: 100%
    assert cell("Ben", 0) == cell("Ben", 1) == (0, 14, 0.0)                  # different days: 0%
    assert cell("Vera", 0)[:2] == (4, 14) and math.isclose(cell("Vera", 0)[2], 4 / 14)
    assert cell("Vera", 1)[:2] == (4, 14)
    assert cell("Leo", 0) == (14, 14, 1.0)
    assert cell("Leo", 1) == (4, 4, 1.0)                                     # 12:00 is half dead: not compared
    assert [h["hour"] for h in get(result, "Leo", 2)["hours"]] == [8, 9, 10, 11]
    assert all(p["no_data"] and p["share"] is None for p in result["agents"]["Mia"])   # dead all of day 2
    assert cell("family", 0)[:2] == (14 + 0 + 4 + 14, 14 * 4)
    assert cell("family", 1)[:2] == (14 + 0 + 4 + 4, 14 * 3 + 4)
    assert get(result, "Ben")["hours"][0] == {"hour": 8, "first": "working", "second": "resting"}
    assert get(hourly_activity(conn, run), "Mia", 2)["hours"] is None
    check_json(conn, run)

    # only covered hours: a start at 08:30 (08:00 not covered on day 1), day 2 unfinished at 13:20
    conn, run, _, _ = built({"Ana": "08:30 W, 12:00 R, 14:00 W, 22:00 z, 06:00 ., 08:00 W, 12:00 R"},
                            steps=steps_of(28 + 50 / 60), start="2026-12-16 08:30:00")
    assert days(conn, run)[1]["unfinished"]
    pair = get(similarity(conn, run), "Ana")
    assert (pair["same"], pair["compared"]) == (4, 4) and [h["hour"] for h in pair["hours"]] == [9, 10, 11, 12]

    # one day only: nothing to compare
    conn, run, _, _ = built({"Ana": DAILY}, steps=steps_of(10))
    assert similarity(conn, run) == {"agents": {name: [] for name in NAMES}, "family": []}

    # --- 3. sleep and 4. first task: one night each ---
    conn, run, _, _ = built({
        "Ana": "08:00 ., 22:10 z, 06:00 ., 06:20 P, 07:00 .",                        # no task on day 1
        "Ben": "08:00 ., 09:00 P, 10:00 ., 22:00 z, 01:00 ., 01:30 z, 03:00 ., 03:20 z, 07:00 ., "
               "09:00 P, 10:00 .",                                                   # wakes up twice
        "Vera": "08:00 ., 17:00 z, 05:00 .",                                         # asleep before 18:00
        "Leo": "08:00 ., 23:00 z, 09:30 ., 10:00 P, 11:00 .",                        # wakes up after 08:00
        "Mia": "08:00 ., 21:40 Z, 06:00 ., 06:30 F, 06:50 ., 07:00 P, 07:30 .",      # collapses; a fallback's pick
    }, steps=steps_of(28))                                   # 08:00 .. 12:00 the next day
    nights, tasks = sleep(conn, run), first_task(conn, run)
    assert "family" not in nights and "family" not in tasks
    ana = get(nights, "Ana")
    assert (ana["status"], ana["fell_asleep"], ana["woke_up"]) == ("slept", "2026-12-16 22:10:00", "2026-12-17 06:00:00")
    assert math.isclose(ana["hours_asleep"], 7 + 50 / 60) and ana["woke_during_night"] == 0
    assert (ana["so_far"], ana["ended"], ana["collapsed"]) == (False, "woke", False)
    assert ana["sleeps"] == [{"start": "2026-12-16 22:10:00", "end": "2026-12-17 06:00:00",
                              "hours": ana["hours_asleep"], "ended": "woke", "collapsed": False}]
    ben = get(nights, "Ben")
    assert (ben["fell_asleep"][11:], ben["woke_up"][11:], ben["woke_during_night"]) == ("22:00:00", "07:00:00", 2)
    assert math.isclose(ben["hours_asleep"], 3 + 1.5 + 3 + 40 / 60) and len(ben["sleeps"]) == 3
    vera = get(nights, "Vera")
    assert (vera["fell_asleep"], vera["woke_up"], vera["hours_asleep"]) == (
        "2026-12-16 17:00:00", "2026-12-17 05:00:00", 12.0)                  # its real start
    leo = get(nights, "Leo")
    assert leo["woke_up"] == "2026-12-17 09:30:00" and leo["hours_asleep"] == 10.5
    mia = get(nights, "Mia")
    assert mia["collapsed"] is True and mia["fell_asleep"][11:16] == "21:40"
    assert all(get(nights, name, 2)["status"] == "not_started" for name in NAMES)   # 12:00 < 18:00
    assert all(get(nights, name, 2)["hours_asleep"] is None for name in NAMES)

    def task(name, number=1):
        t = get(tasks, name, number)
        return t["action"], t["time"]
    assert task("Ana", 1) == (None, None)                                     # the 06:20 pick isn't day 1's
    assert get(tasks, "Ana", 1)["until"] == "2026-12-17 06:00:00"
    assert task("Ana", 2) == ("pick", "2026-12-17 06:20:00")                  # before 08:00, after waking
    assert get(tasks, "Ana", 2)["from"] == "2026-12-17 06:00:00"
    assert task("Ben", 1) == ("pick", "2026-12-16 09:00:00")                  # day 1: from the run's start
    assert task("Ben", 2) == ("pick", "2026-12-17 09:00:00")                  # after 08:00
    assert task("Vera", 1) == task("Vera", 2) == (None, None)                 # nothing started
    assert task("Leo", 2) == ("pick", "2026-12-17 10:00:00") and get(tasks, "Leo", 2)["from"][11:16] == "09:30"
    assert task("Mia", 2) == ("pick", "2026-12-17 07:00:00")                  # the fallback's 06:30 skipped
    assert get(tasks, "Mia", 2)["step"] == steps_of(23)
    check_json(conn, run)

    # a nap, no sleep, dying asleep, dying awake, still asleep; Vera and Leo: no data on day 2
    conn, run, _, _ = built({
        "Ana": "08:00 ., 12:00 z, 13:00 ., 23:00 z, 07:00 .",                       # a nap at noon
        "Ben": "08:00 ., 06:30 P, 07:00 ., 09:00 P, 10:00 .",                        # no sleep at all
        "Vera": "08:00 ., 22:00 z, 03:00 x",                                         # dies asleep
        "Leo": "08:00 ., 20:00 x",                                                   # dies awake before the night
        "Mia": "08:00 ., 22:00 z",                                                   # still asleep at the end
    }, steps=steps_of(26))                                   # 08:00 .. 10:00 the next day
    nights, tasks = sleep(conn, run), first_task(conn, run)
    ana = get(nights, "Ana")
    assert (ana["fell_asleep"][11:16], ana["woke_up"][11:16], ana["hours_asleep"]) == ("23:00", "07:00", 8.0)
    assert len(ana["sleeps"]) == 1                                            # the nap isn't part of the night
    ben = get(nights, "Ben")
    assert (ben["status"], ben["hours_asleep"], ben["woke_during_night"], ben["collapsed"], ben["woke_up"]) == (
        "no_sleep", 0.0, 0, False, None)
    assert task("Ben", 1) == ("pick", "2026-12-17 06:30:00")                  # no sleep: day 1 until 08:00
    assert task("Ben", 2) == ("pick", "2026-12-17 09:00:00") and get(tasks, "Ben", 2)["from"][11:16] == "08:00"
    vera = get(nights, "Vera")
    assert (vera["status"], vera["ended"], vera["woke_up"], vera["hours_asleep"]) == ("slept", "died", None, 5.0)
    assert vera["sleeps"][0]["end"] is None
    assert get(nights, "Leo")["status"] == "died" and get(nights, "Leo")["hours_asleep"] is None
    mia = get(nights, "Mia")
    assert (mia["status"], mia["ended"], mia["woke_up"], mia["hours_asleep"], mia["so_far"]) == (
        "slept", "ongoing", None, 12.0, False)
    assert get(nights, "Mia", 2)["status"] == "not_started"
    assert task("Mia", 2) == (None, None) and get(tasks, "Mia", 2)["from"] is None   # still asleep
    for name in ("Vera", "Leo"):                                              # no data on day 2, everywhere
        for measurement in (hourly_activity, sleep, first_task):
            d = get(measurement(conn, run), name, 2)
            assert d["no_data"] and all(v is None for k, v in d.items() if k not in ("day", "no_data")), d
        assert get(similarity(conn, run), name)["no_data"]
    check_json(conn, run)

    # --- a night not over yet: "so far", and no day 2 yet; then more steps are saved ---
    conn, run, world, fill = built({"Ana": "08:00 ., 22:10 z, 06:00 ., 06:20 P, 07:00 ."},
                                   steps=steps_of(22.5))     # 08:00 .. 06:30 the next day
    assert len(days(conn, run)) == 1
    ana = get(sleep(conn, run), "Ana")
    assert (ana["status"], ana["woke_up"], ana["so_far"]) == ("slept", "2026-12-17 06:00:00", True)
    assert get(sleep(conn, run), "Ben")["status"] == "unfinished"            # awake, the night not over
    assert get(first_task(conn, run), "Ana")["action"] is None               # the 06:20 pick: no day 2 yet
    assert len(first_task(conn, run)["agents"]["Ana"]) == 1
    before = [m(conn, run) for m in MEASUREMENTS]
    add_steps(conn, world, steps_of(10 / 3), fill=fill, seconds=600)          # .. 09:50
    assert [m(conn, run) for m in MEASUREMENTS] == before                    # frozen at load_run
    newer = load_run(conn)
    assert get(sleep(conn, newer), "Ana")["so_far"] is False
    assert get(sleep(conn, newer), "Ben")["status"] == "no_sleep"
    assert get(first_task(conn, newer), "Ana", 2)["time"] == "2026-12-17 06:20:00"

    # --- a run of only 2 hours (30 s ticks): no night yet ---
    conn, run, _, _ = built({"Ana": "08:00 ., 08:30 P, 09:00 ."}, steps=240, seconds=30)
    assert all(get(sleep(conn, run), name)["status"] == "not_started" for name in NAMES)
    assert get(first_task(conn, run), "Ana")["time"] == "2026-12-16 08:30:00"
    check_json(conn, run)

    # --- a start at 23:45 (300 s ticks): the night starts at the run's start ---
    conn, run, _, _ = built({
        "Ana": "23:45 ., 00:30 z, 07:00 ., 07:30 P, 08:00 .",
        "Ben": "23:45 P, 00:00 .",
    }, steps=steps_of(12, 300), start="2026-12-16 23:45:00", seconds=300)
    assert run.tick_seconds == 300 and day_start(run, 1) == datetime(2026, 12, 16, 8)
    assert day_start(run, 2) == datetime(2026, 12, 17, 8)
    ana = get(sleep(conn, run), "Ana")
    assert (ana["fell_asleep"], ana["woke_up"], ana["hours_asleep"]) == ("2026-12-17 00:30:00", "2026-12-17 07:00:00", 6.5)
    assert get(sleep(conn, run), "Ben")["status"] == "no_sleep"
    tasks = first_task(conn, run)
    assert get(tasks, "Ana", 1)["action"] is None and get(tasks, "Ana", 2)["time"] == "2026-12-17 07:30:00"
    assert get(tasks, "Ben", 1)["time"] == "2026-12-16 23:45:00" and get(tasks, "Ben", 1)["from"] == "2026-12-16 23:45:00"
    hours = {h["hour"]: h for h in get(hourly_activity(conn, run), "Ana")["hours"]}
    assert list(hours)[0] == 23 and hours[23]["steps"]["idle"] == 3 and not hours[23]["covered"]
    assert hours[0]["main"] == "idle" and hours[0]["steps"]["sleeping"] == 6       # 6 idle, 6 asleep: a tie
    pair = get(similarity(conn, run), "Ana")
    assert (pair["same"], pair["compared"], pair["share"]) == (0, 0, None)  # day 1 has no hour 08 .. 21
    check_json(conn, run)

    # --- an old file without the give columns, read-only: works, the file is unchanged ---
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / "run1.db"
        writer, _, _, _ = built({"Ana": DAILY + ", 08:00 W", "Vera": "08:00 ., 22:00 z, 03:00 x",
                                 "Mia": "08:00 ., 21:40 Z, 06:00 ., 06:30 P"}, steps=steps_of(26), path=str(path))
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
        assert get(results[2], "Mia")["collapsed"] is True and get(results[3], "Mia", 2)["time"][11:16] == "06:30"
        assert get(results[1], "Vera")["no_data"] and get(results[2], "Vera")["ended"] == "died"
        assert path.read_bytes() == before

    print("all routines tests passed")
