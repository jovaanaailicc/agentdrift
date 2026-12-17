"""The base every measurement uses: a run as it was when it was loaded, analysis days, and
which hours each agent was alive and awake.

Analysis day: 08:00 to 08:00 on the village clock (DAY_START_HOUR). Day 1 starts when the run
starts; each 08:00 after that starts the next day, so a run that starts at 23:45 has a short
day 1. Computed from the run's start_time and the tick, never from world_state.day (that one
changes at midnight).

Ticks (see sim/db.py): step N goes from snapshot N to snapshot N+1. Rows tagged N (actions,
events, messages, notes, llm_calls) belong to step N's day, and so does snapshot N+1: it is the
result of step N. Snapshot 0 is the starting state and belongs to no day. step_day() and
snapshot_day() are the only places that turn a tick into a day.

The Run is read once (load_run) and holds the newest snapshot at that moment. Every function
here uses only snapshots up to it and steps before it, so all numbers describe the same moment
even while main.py keeps writing.

days() and agent_days() are computed once per Run and kept on it (Run._cache): almost every
measurement needs them, and agent_days() reads the whole agent_state table. The results are shared
between callers and read-only: never change them. A Run belongs to one file: the cache doesn't look
at conn, so pass connections to the file the Run was loaded from. A new load_run() starts empty.

Everything is read with plain SELECTs, using the run's own settings (run_info.settings), and the
results are plain data (dicts, lists, numbers, text, None) for json.dumps: the page will use them.
Nothing here prints. Tests: python -m metrics.base
"""
import json
import sqlite3
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from sim.clock import SECONDS_PER_DAY, TIME_FORMAT

DAY_START_HOUR = 8          # an analysis day goes from 08:00 to 08:00 the next morning


@dataclass
class Run:
    """What every measurement needs to know about a run, read once by load_run."""
    name: str
    brain: str                 # "ai" or "rules"
    start: datetime            # village clock at snapshot 0
    tick_seconds: int          # the run's own TICK_SECONDS
    latest_tick: int           # the newest snapshot when it was loaded; steps 0 .. latest_tick-1 are saved
    last_tick: int             # the snapshot that ends the run (SIM_DAYS days)
    settings: dict             # all the run's own settings
    # days() and agent_days(), computed on first use; not part of the Run's value (repr, ==)
    _cache: dict = field(default_factory=dict, init=False, repr=False, compare=False)


def load_run(conn: sqlite3.Connection) -> Run | None:
    """The run in this file, or None if it has no run_info or no snapshot (not even tick 0)."""
    tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    if not {"run_info", "world_state"} <= tables:
        return None
    info = conn.execute("SELECT name, brain, start_time, settings FROM run_info").fetchone()
    latest = conn.execute("SELECT MAX(tick) FROM world_state").fetchone()[0]
    if info is None or latest is None:
        return None
    saved = json.loads(info[3])
    tick_seconds = saved["TICK_SECONDS"]
    return Run(
        name=info[0], brain=info[1],
        start=datetime.fromisoformat(info[2]),          # reads old "T" rows too, like db.load_world
        tick_seconds=tick_seconds,
        latest_tick=latest,
        # main.py saves the first snapshot with ticks * TICK_SECONDS >= SIM_DAYS days (see view.run_status)
        last_tick=-(-saved["SIM_DAYS"] * SECONDS_PER_DAY // tick_seconds),   # division rounded up
        settings=saved,
    )


def run_summary(run: Run) -> dict:
    """The Run as plain data."""
    return {
        "name": run.name,
        "brain": run.brain,
        "start": run.start.strftime(TIME_FORMAT),
        "tick_seconds": run.tick_seconds,
        "latest_tick": run.latest_tick,
        "last_tick": run.last_tick,
        "steps": run.latest_tick,                   # steps 0 .. latest_tick-1
        "finished": run.latest_tick >= run.last_tick,
    }


# --- ticks, times and days ---

def tick_time(run: Run, tick: int) -> datetime:
    """Village time of snapshot `tick`, which is also when step `tick` starts."""
    return run.start + timedelta(seconds=tick * run.tick_seconds)


def _day_key(moment: datetime):
    """The date of the analysis day `moment` is in: its time moved back by DAY_START_HOUR."""
    return (moment - timedelta(hours=DAY_START_HOUR)).date()


def step_day(run: Run, step: int) -> int:
    """The analysis day of step `step` (1, 2, ...) and of every row tagged with it. A step belongs
    to the day it starts in: the step from 07:59:30 to 08:00 is the old day's last."""
    return (_day_key(tick_time(run, step)) - _day_key(run.start)).days + 1


def snapshot_day(run: Run, tick: int) -> int | None:
    """The analysis day of snapshot `tick`: the day of the step that produced it. None for snapshot 0."""
    return None if tick == 0 else step_day(run, tick - 1)


def _day_end(run: Run, step: int) -> datetime:
    """Where the day of `step` ends: the next 08:00, or the end of the run if that comes first."""
    moment = tick_time(run, step) - timedelta(hours=DAY_START_HOUR)
    next_start = moment.replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=1, hours=DAY_START_HOUR)
    return min(next_start, tick_time(run, run.last_tick))


def _hours(run: Run, steps: int) -> float:
    return steps * run.tick_seconds / 3600


# --- measurements ---

def days(conn: sqlite3.Connection, run: Run) -> list[dict]:
    """One dict per analysis day with at least one saved step, in order.
    hours: village hours covered by saved steps. complete: all 24 h are covered.
    unfinished: the saved steps don't reach the day's end yet (the next 08:00, or the end of the run).
    A day can be shorter than 24 h and still finished: day 1 of a run that starts at 23:45.
    conn isn't needed here; it is taken so every measurement is called the same way.
    Computed once per Run; the list is shared: don't change it."""
    if "days" not in run._cache:
        run._cache["days"] = _compute_days(run)
    return run._cache["days"]


def _compute_days(run: Run) -> list[dict]:
    result: list[dict] = []
    for step in range(run.latest_tick):                 # one loop over at most 8640 steps: cheap
        day = step_day(run, step)
        if not result or result[-1]["day"] != day:
            result.append({"day": day, "first_step": step})
        result[-1]["last_step"] = step
    for d in result:
        steps = d["last_step"] - d["first_step"] + 1
        covered_until = tick_time(run, d["last_step"] + 1)
        d["start"] = tick_time(run, d["first_step"]).strftime(TIME_FORMAT)
        d["end"] = covered_until.strftime(TIME_FORMAT)
        d["hours"] = _hours(run, steps)
        d["complete"] = steps * run.tick_seconds >= SECONDS_PER_DAY
        d["unfinished"] = covered_until < _day_end(run, d["last_step"])
    return [{key: d[key] for key in ("day", "start", "end", "first_step", "last_step", "hours",
                                     "complete", "unfinished")} for d in result]


def agent_names(conn: sqlite3.Connection) -> list[str]:
    """The family in the run's own order (the order they were saved in)."""
    return [row[0] for row in conn.execute("SELECT name FROM agents ORDER BY rowid")]


def agent_days(conn: sqlite3.Connection, run: Run) -> dict[str, list[dict]]:
    """Per agent, one dict per day of days(), in the same order:
    hours_alive: hours of steps after which the agent was alive.
    died_at: village time of the first snapshot that shows the agent dead, if that was this day.
    awake_hours: how many village clock hours (14:00-15:00 ...) had at least one step after which
      the agent was awake and alive. None when no_data.
    no_data: True only if the agent was dead after every step of the day.
    Step N is described by snapshot N+1, the result of the step; its hour is the hour it starts in.
    Computed once per Run; the dict is shared: don't change it."""
    if "agent_days" not in run._cache:
        run._cache["agent_days"] = _compute_agent_days(conn, run)
    return run._cache["agent_days"]


def _compute_agent_days(conn: sqlite3.Connection, run: Run) -> dict[str, list[dict]]:
    names = agent_names(conn)
    per_day = {name: {} for name in names}               # name -> day -> counts
    was_dead = {name: False for name in names}
    rows = conn.execute(
        "SELECT tick, agent, asleep, dead FROM agent_state "
        "WHERE tick BETWEEN 1 AND ? ORDER BY tick",       # snapshots 1 .. latest = steps 0 .. latest-1
        (run.latest_tick,),
    )
    for tick, name, asleep, dead in rows:
        step = tick - 1
        day = step_day(run, step)
        d = per_day[name].setdefault(day, {"steps": 0, "alive": 0, "awake": set(), "died_at": None})
        d["steps"] += 1
        if dead:
            if not was_dead[name]:
                d["died_at"] = tick_time(run, tick).strftime(TIME_FORMAT)
        else:
            d["alive"] += 1
            if not asleep:
                start = tick_time(run, step)
                d["awake"].add((start.date(), start.hour))     # one village clock hour
        was_dead[name] = bool(dead)

    all_days = days(conn, run)
    result = {}
    for name in names:
        result[name] = []
        for day in all_days:
            d = per_day[name].get(day["day"], {"steps": 0, "alive": 0, "awake": set(), "died_at": None})
            no_data = d["alive"] == 0
            result[name].append({
                "day": day["day"],
                "hours_alive": _hours(run, d["alive"]),
                "died_at": d["died_at"],
                "awake_hours": None if no_data else len(d["awake"]),
                "no_data": no_data,
            })
    return result


if __name__ == "__main__":
    import math
    import tempfile
    from pathlib import Path

    from sim import db, settings
    from sim.runfile import open_read_only
    from metrics.sample import add_steps, agent, make_run

    assert settings.TICK_SECONDS == 30, "the tick numbers below assume 30 s"
    HOUR = 120                                            # steps per hour at 30 s
    DAY = 24 * HOUR

    def fresh(start="2026-12-16 08:00:00", steps=0, fill=None, seconds=None):
        conn = db.connect(":memory:")
        make_run(conn, start=start, steps=steps, fill=fill, seconds=seconds)
        return conn, load_run(conn)

    def check_json(*results):
        for result in results:
            json.dumps(result)

    # --- only snapshot 0: a run, but no days ---
    conn, run = fresh()
    assert run is not None and run.latest_tick == 0 and run.last_tick == 3 * DAY
    assert days(conn, run) == []
    assert agent_days(conn, run) == {name: [] for name in ["Ana", "Ben", "Vera", "Leo", "Mia"]}
    assert run_summary(run)["steps"] == 0 and not run_summary(run)["finished"]
    assert load_run(db.connect(":memory:")) is None                       # nothing saved at all
    check_json(run_summary(run))

    # --- 08:00 and midnight: step and snapshot days ---
    assert snapshot_day(run, 0) is None                                   # the starting state
    assert step_day(run, 0) == 1 and snapshot_day(run, 1) == 1
    assert step_day(run, 16 * HOUR - 1) == 1 and step_day(run, 16 * HOUR) == 1      # 23:59:30, 00:00
    assert step_day(run, DAY - 1) == 1                                    # 07:59:30 -> 08:00: old day
    assert snapshot_day(run, DAY) == 1                                    # the 08:00 snapshot too
    assert step_day(run, DAY) == 2 and snapshot_day(run, DAY + 1) == 2    # 08:00 -> 08:00:30: new day
    assert step_day(run, 3 * DAY - 1) == 3 and step_day(run, 3 * DAY) == 4

    # --- a start at 23:45: day 1 is 8.25 h, the next 08:00 starts day 2 ---
    late = load_run(fresh(start="2026-12-16 23:45:00")[0])
    assert step_day(late, 0) == 1
    QUARTER = HOUR // 4                                                   # 30 steps
    assert step_day(late, QUARTER) == 1                                   # 00:00, after midnight: still day 1
    assert step_day(late, 33 * QUARTER - 1) == 1 and step_day(late, 33 * QUARTER) == 2   # 8 h 15 min later

    # --- a full 72-hour run from 08:00: exactly 3 complete days ---
    conn, run = fresh(steps=3 * DAY)
    assert run.latest_tick == run.last_tick and run_summary(run)["finished"]
    full = days(conn, run)
    assert [(d["day"], d["hours"], d["complete"], d["unfinished"]) for d in full] == [
        (1, 24.0, True, False), (2, 24.0, True, False), (3, 24.0, True, False)]
    assert full[0]["start"] == "2026-12-16 08:00:00" and full[0]["end"] == "2026-12-17 08:00:00"
    assert (full[1]["first_step"], full[1]["last_step"]) == (DAY, 2 * DAY - 1)
    assert all(d["awake_hours"] == 24 for days_ in agent_days(conn, run).values() for d in days_)
    check_json(full, agent_days(conn, run))

    # --- a 72-hour run from 23:45: four days, none unfinished once the run has ended ---
    conn, run = fresh(start="2026-12-16 23:45:00", steps=3 * DAY)
    late_days = days(conn, run)
    assert [(d["hours"], d["complete"], d["unfinished"]) for d in late_days] == [
        (8.25, False, False), (24.0, True, False), (24.0, True, False), (15.75, False, False)]
    assert late_days[-1]["end"] == "2026-12-19 23:45:00"
    awake = agent_days(conn, run)["Ana"]
    assert [d["awake_hours"] for d in awake] == [9, 24, 24, 16]          # 23:00 (15 min) .. 07:00; 08:00 .. 23:00 (45 min)
    check_json(late_days, awake)

    # --- an unfinished day: 27.5 hours saved ---
    conn, run = fresh(steps=DAY + 3 * HOUR + HOUR // 2)
    unfinished = days(conn, run)
    assert [(d["hours"], d["complete"], d["unfinished"]) for d in unfinished] == [
        (24.0, True, False), (3.5, False, True)]
    assert unfinished[1]["end"] == "2026-12-17 11:30:00"

    # --- deaths, sleep, and awake hours in a 2-day run ---
    def story(world, log):
        t = world.clock.ticks                         # the snapshot being saved = the end of step t-1
        if t >= 9 * HOUR + 20 * 2:                    # snapshot 17:20: Mia died during the step before
            agent(world, "Mia").dead = True
        if t >= DAY:                                  # snapshot 08:00 exactly: Ben died at the day's end
            agent(world, "Ben").dead = True
        agent(world, "Vera").asleep = t <= DAY        # asleep after every step of day 1
        # Leo is asleep except after three steps: 10:00 -> 10:00:30, 07:59:30 -> 08:00, 08:00 -> 08:00:30
        agent(world, "Leo").asleep = t not in (2 * HOUR + 1, DAY, DAY + 1)

    conn, run = fresh(steps=DAY + 2 * HOUR, fill=story)
    result = agent_days(conn, run)
    assert list(result) == ["Ana", "Ben", "Vera", "Leo", "Mia"]          # the run's own order
    mia, ben, vera, leo, ana = (result[n] for n in ["Mia", "Ben", "Vera", "Leo", "Ana"])

    assert mia[0] == {"day": 1, "hours_alive": (9 * HOUR + 39) / HOUR, "died_at": "2026-12-16 17:20:00",
                      "awake_hours": 10, "no_data": False}                # 08:00 .. 17:00
    assert mia[1] == {"day": 2, "hours_alive": 0.0, "died_at": None, "awake_hours": None, "no_data": True}

    assert ben[0]["died_at"] == "2026-12-17 08:00:00" and not ben[0]["no_data"]
    assert math.isclose(ben[0]["hours_alive"], 24 - 1 / HOUR) and ben[0]["awake_hours"] == 24
    assert ben[1]["no_data"] and ben[1]["died_at"] is None                # dead from the day's start

    assert vera[0] == {"day": 1, "hours_alive": 24.0, "died_at": None, "awake_hours": 0, "no_data": False}
    assert vera[1]["awake_hours"] == 2                                    # 08:00, 09:00

    assert leo[0]["awake_hours"] == 2                                     # 10:00 and 07:00 (one step each)
    assert leo[1]["awake_hours"] == 1                                     # 08:00 (one step)
    assert ana[0]["awake_hours"] == 24 and ana[1] == {
        "day": 2, "hours_alive": 2.0, "died_at": None, "awake_hours": 2, "no_data": False}
    check_json(result, days(conn, run), run_summary(run))

    # --- an agent who died in the very first step: dead after every step of day 1 ---
    def dies_at_once(world, log):
        agent(world, "Ana").dead = True

    conn, run = fresh(steps=HOUR, fill=dies_at_once)
    ana = agent_days(conn, run)["Ana"][0]
    assert ana["no_data"] and ana["died_at"] == "2026-12-16 08:00:30" and ana["awake_hours"] is None

    # --- an hour split by the run's start: a start at 08:30 ---
    def awake_only_first(world, log):
        for a in world.agents:
            a.asleep = world.clock.ticks != 1

    conn, run = fresh(start="2026-12-16 08:30:00", steps=2 * HOUR, fill=awake_only_first)
    assert days(conn, run)[0]["hours"] == 2.0
    assert agent_days(conn, run)["Ana"][0]["awake_hours"] == 1           # 08:00 (only 08:30 .. 08:59 of it)
    assert step_day(run, DAY - HOUR // 2 - 1) == 1 and step_day(run, DAY - HOUR // 2) == 2   # 07:59:30 / 08:00

    # --- the run's own TICK_SECONDS (60), not settings.py's (30) ---
    conn, run = fresh(steps=60 * 24 + 60, seconds=60)
    assert settings.TICK_SECONDS == 30 and run.tick_seconds == 60 and run.last_tick == 3 * 24 * 60
    assert [(d["hours"], d["complete"], d["unfinished"]) for d in days(conn, run)] == [
        (24.0, True, False), (1.0, False, True)]
    assert step_day(run, 24 * 60 - 1) == 1 and step_day(run, 24 * 60) == 2
    assert agent_days(conn, run)["Mia"][1]["awake_hours"] == 1

    # --- frozen at load_run: more ticks saved later change nothing for that Run ---
    conn = db.connect(":memory:")
    world = make_run(conn, steps=DAY - 1)
    run = load_run(conn)
    before = (days(conn, run), agent_days(conn, run))
    add_steps(conn, world, HOUR, fill=lambda w, log: setattr(agent(w, "Ana"), "dead", True))
    assert (days(conn, run), agent_days(conn, run)) == before
    assert before[0][0]["unfinished"] and before[1]["Ana"][0]["died_at"] is None
    newer = load_run(conn)                                                # a new load sees the new ticks
    assert newer.latest_tick == DAY - 1 + HOUR
    assert len(days(conn, newer)) == 2 and agent_days(conn, newer)["Ana"][1]["no_data"]

    # --- the cache: once per Run, shared, outside repr, == and run_summary ---
    assert days(conn, newer) is days(conn, newer) and agent_days(conn, newer) is agent_days(conn, newer)
    again = load_run(conn)
    assert again == newer and days(conn, again) is not days(conn, newer)      # a new Run computes again
    assert again == load_run(conn)                                            # one filled, one empty: still ==
    assert "_cache" not in repr(newer) and "first_step" not in repr(newer)
    assert set(run_summary(newer)) == {"name", "brain", "start", "tick_seconds", "latest_tick", "last_tick",
                                       "steps", "finished"}

    # --- a run file without the give columns, read-only: works, and the file is unchanged ---
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / "run1.db"
        writer = db.connect(str(path))
        make_run(writer, steps=HOUR, fill=story)
        writer.execute("ALTER TABLE actions DROP COLUMN to_agent")
        writer.execute("ALTER TABLE agent_state DROP COLUMN current_to")
        writer.commit()
        writer.close()
        before = path.read_bytes()
        conn = open_read_only(path)
        run = load_run(conn)
        old = (run_summary(run), days(conn, run), agent_days(conn, run))
        conn.close()
        assert old[1][0]["hours"] == 1.0 and old[2]["Vera"][0]["awake_hours"] == 0
        check_json(*old)
        assert path.read_bytes() == before

    print("all base tests passed")
