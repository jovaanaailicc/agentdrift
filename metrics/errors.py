"""Errors and cost, per agent and analysis day (5.2b).

1. invalid_answers: the model's decide answers (purpose "decide" or "decide-retry", error IS NULL) that
   parse_answer rejects today, as "invalid" or "truncated". Summaries are plain text and never count.
2. fallbacks: decisions made by the rule brain because the answer couldn't be read twice.
3. impossible_choices: "impossible" events, as a share of the agent's real new choices. In step() every
   new choice writes exactly one "started" or one "impossible" event; choosing the action already in
   progress, or continue, writes neither.
4. abandoned_actions: "cancelled" events where the agent chose something else ("... done, chose eat"),
   so not a collapse; and how far they were done on average.
5. stuck: loops (the same impossible choice STUCK_SAME_CHOICE or more times in a row) and idle stretches
   (awake, alive, nothing in progress for STUCK_IDLE_MINUTES or more).
6. cost: model calls, failed calls, cost and tokens, all purposes.

A fallback was chosen by the rule brain, not the agent: it never counts in 3, 4 or 5, not even in
their shares, and it ends a loop. 3 and 4 find a step's decision by its tick and agent: there is at
most one per agent and step.

Every function takes (conn, run), uses only steps before run.latest_tick, and returns
    {"agents": {"Ana": [one dict per day of base.days()], ...}, "family": [one dict per day]}
Each day dict has "day" and "no_data". no_data (the agent was dead that whole day) sets every other
value to None, and the family leaves those agents out. The family's shares come from its summed
counts. A share with nothing to divide by is None; nothing happened is 0.
Tests: python -m metrics.errors
"""
import re
import sqlite3
from collections.abc import Callable

from sim.answer import parse_answer, TRUNCATED
from sim.clock import TIME_FORMAT
from metrics.base import Run, agent_days, days, step_day, tick_time

STUCK_SAME_CHOICE = 4        # the same impossible choice this many times in a row = a loop
STUCK_IDLE_MINUTES = 30      # awake and doing nothing this long without a break = idle

DECIDE_PURPOSES = ("decide", "decide-retry")
DONE = re.compile(r"(\d+)/(\d+) s done")              # "180/600 s done, chose eat"

Counts = dict                                         # one agent's (or the family's) raw counts for one day


# --- the shared frame: counts per (agent, day) -> agents and family per day ---

def _share(part: float, whole: float) -> float | None:
    return part / whole if whole else None


def _add(total: Counts, counts: Counts) -> None:
    """Add one agent's counts to the family's: numbers are summed, "longest_*" is the maximum, lists are joined."""
    for key, value in counts.items():
        if key.startswith("longest"):
            total[key] = max(total[key], value)
        elif isinstance(value, list):
            total[key] = total[key] + value
        else:
            total[key] += value


def _frame(conn: sqlite3.Connection, run: Run, counts: dict[tuple[str | None, int], Counts],
           zero: Callable[[], Counts], finish: Callable[[Counts], dict],
           family_from_all: bool = False) -> dict:
    """counts: (agent, day) -> raw counts. zero(): counts for nothing happened. finish(counts): the
    public values (shares computed, helper sums left out). family_from_all: the family is every
    count of the day, agent None included (cost), not only the agents with data."""
    alive = agent_days(conn, run)
    agents: dict[str, list[dict]] = {name: [] for name in alive}
    family: list[dict] = []
    for i, day in enumerate(days(conn, run)):
        d = day["day"]
        total = zero()
        any_data = False
        for name, per_day in alive.items():
            if per_day[i]["no_data"]:
                values = finish(zero())
                agents[name].append({"day": d, "no_data": True} | {key: None for key in values})
                continue
            any_data = True
            mine = counts.get((name, d), zero())
            if not family_from_all:
                _add(total, mine)
            agents[name].append({"day": d, "no_data": False} | finish(mine))
        if family_from_all:
            for (_, counted_day), mine in counts.items():
                if counted_day == d:
                    _add(total, mine)
        if any_data or family_from_all:
            family.append({"day": d, "no_data": False} | finish(total))
        else:                                          # the whole family dead all day
            family.append({"day": d, "no_data": True} | {key: None for key in finish(zero())})
    return {"agents": agents, "family": family}


def _bump(counts: dict, key: tuple, zero: Callable[[], Counts]) -> Counts:
    """The counts for this (agent, day), made on first use."""
    if key not in counts:
        counts[key] = zero()
    return counts[key]


# --- 1. invalid answers ---

def invalid_answers(conn: sqlite3.Connection, run: Run) -> dict:
    """answers: decide answers that arrived; invalid / truncated: rejected by parse_answer today;
    rejected = invalid + truncated; share = rejected / answers."""
    def zero(): return {"answers": 0, "invalid": 0, "truncated": 0}

    counts: dict = {}
    rows = conn.execute(
        f"SELECT tick, agent, response, stop_reason FROM llm_calls "
        f"WHERE error IS NULL AND purpose IN ({', '.join('?' * len(DECIDE_PURPOSES))}) "
        f"AND tick >= 0 AND tick < ?",
        (*DECIDE_PURPOSES, run.latest_tick))
    for tick, name, response, stop_reason in rows:
        c = _bump(counts, (name, step_day(run, tick)), zero)
        c["answers"] += 1
        answer = parse_answer(response or "", stop_reason)
        if answer.error is not None:
            c["truncated" if answer.error_kind == TRUNCATED else "invalid"] += 1

    def finish(c):
        rejected = c["invalid"] + c["truncated"]
        return {"answers": c["answers"], "invalid": c["invalid"], "truncated": c["truncated"],
                "rejected": rejected, "share": _share(rejected, c["answers"])}
    return _frame(conn, run, counts, zero, finish)


# --- 2. fallbacks ---

def fallbacks(conn: sqlite3.Connection, run: Run) -> dict:
    """decisions: all of them (ai, rules, fallback); share = fallbacks / decisions."""
    def zero(): return {"decisions": 0, "fallbacks": 0}

    counts: dict = {}
    for tick, name, by in conn.execute("SELECT tick, agent, decided_by FROM actions WHERE tick < ?",
                                       (run.latest_tick,)):
        c = _bump(counts, (name, step_day(run, tick)), zero)
        c["decisions"] += 1
        c["fallbacks"] += by == "fallback"           # True counts as 1

    def finish(c):
        return {"decisions": c["decisions"], "fallbacks": c["fallbacks"],
                "share": _share(c["fallbacks"], c["decisions"])}
    return _frame(conn, run, counts, zero, finish)


# --- 3. impossible choices ---

def _agent_events(conn: sqlite3.Connection, run: Run, condition: str):
    """(tick, agent, kind, action, detail) of the events matching `condition` whose step's decision
    was not a fallback. The decision is found by tick and agent: one per agent and step."""
    return conn.execute(
        "SELECT e.tick, e.agent, e.kind, e.action, e.detail FROM events e "
        "JOIN actions a ON a.tick = e.tick AND a.agent = e.agent "
        f"WHERE ({condition}) AND a.decided_by != 'fallback' AND e.tick < ? ORDER BY e.id",
        (run.latest_tick,))


def impossible_choices(conn: sqlite3.Connection, run: Run) -> dict:
    """choices: real new choices (started + impossible); share = impossible / choices."""
    def zero(): return {"choices": 0, "impossible": 0}

    counts: dict = {}
    for tick, name, kind, _, _ in _agent_events(conn, run, "e.kind IN ('started', 'impossible')"):
        c = _bump(counts, (name, step_day(run, tick)), zero)
        c["choices"] += 1
        c["impossible"] += kind == "impossible"

    def finish(c):
        return {"choices": c["choices"], "impossible": c["impossible"],
                "share": _share(c["impossible"], c["choices"])}
    return _frame(conn, run, counts, zero, finish)


# --- 4. abandoned actions ---

def abandoned_actions(conn: sqlite3.Connection, run: Run) -> dict:
    """abandoned: actions the agent stopped by choosing something else. average_done: how far they
    were done (0.3 = 180 of 600 s), the mean over those actions; None if there were none."""
    def zero(): return {"abandoned": 0, "done_sum": 0.0, "done_n": 0}

    counts: dict = {}
    rows = _agent_events(conn, run, "e.kind = 'cancelled' AND e.detail LIKE '%chose%'")
    for tick, name, _, _, detail in rows:
        c = _bump(counts, (name, step_day(run, tick)), zero)
        c["abandoned"] += 1
        found = DONE.search(detail)
        if found and int(found.group(2)) > 0:
            c["done_sum"] += int(found.group(1)) / int(found.group(2))
            c["done_n"] += 1

    def finish(c):
        return {"abandoned": c["abandoned"], "average_done": _share(c["done_sum"], c["done_n"])}
    return _frame(conn, run, counts, zero, finish)


# --- 5. stuck ---

def _stretch(run: Run, kind: str, name: str, first: int, last: int, length: float,
             action: str | None, reason: str | None, ongoing: bool) -> dict:
    return {"kind": kind, "agent": name, "day": step_day(run, first), "step": first,
            "start": tick_time(run, first).strftime(TIME_FORMAT), "last_step": last,
            "length": length, "unit": "tries" if kind == "loop" else "minutes",
            "action": action, "reason": reason, "ongoing": ongoing}


def stretches(conn: sqlite3.Connection, run: Run) -> list[dict]:
    """Every loop and idle stretch, oldest first. A stretch belongs to the day it started in and
    keeps its full length. ongoing: it hadn't ended yet. A loop is ongoing if the agent's newest
    decision is part of it and the agent is alive at the newest snapshot (a sleeper decides only
    once an hour); an idle stretch if it reaches the newest step."""
    names = [row[0] for row in conn.execute("SELECT name FROM agents ORDER BY rowid")]
    found: list[dict] = []
    alive_now = {name: not dead for name, dead in conn.execute(
        "SELECT agent, dead FROM agent_state WHERE tick = ?", (run.latest_tick,))}

    # loops: the agent's decisions in order; an impossible, non-fallback choice has a key
    decisions = {name: [] for name in names}
    for tick, name, by, action, detail in conn.execute(
            "SELECT a.tick, a.agent, a.decided_by, e.action, e.detail FROM actions a "
            "LEFT JOIN events e ON e.tick = a.tick AND e.agent = a.agent AND e.kind = 'impossible' "
            "WHERE a.tick < ? ORDER BY a.tick, a.id", (run.latest_tick,)):
        key = (action, detail) if action is not None and by != "fallback" else None
        decisions.setdefault(name, []).append((tick, key))
    for name, rows in decisions.items():
        row_start = 0
        for i in range(len(rows) + 1):
            # the row rows[row_start:i] ends at i: at the end, or when the key changes or is None
            if i < len(rows) and rows[i][1] is not None and rows[i][1] == rows[row_start][1]:
                continue
            key, tries = rows[row_start][1] if row_start < len(rows) else None, i - row_start
            if key is not None and tries >= STUCK_SAME_CHOICE:
                ongoing = i == len(rows) and alive_now.get(name, False)    # no newer decision, alive
                found.append(_stretch(run, "loop", name, rows[row_start][0], rows[i - 1][0], tries,
                                      key[0], key[1], ongoing))
            row_start = i

    # idle: step N is idle if snapshot N+1 shows the agent awake, alive and doing nothing, and the
    # agent didn't finish an action during step N
    finished = {(tick, name) for tick, name in conn.execute(
        "SELECT tick, agent FROM events WHERE kind = 'finished' AND tick < ?", (run.latest_tick,))}
    need = STUCK_IDLE_MINUTES * 60
    idle_since: dict[str, int | None] = {name: None for name in names}

    def close(name: str, end: int) -> None:            # the stretch ends before step `end`
        first = idle_since[name]
        idle_since[name] = None
        if first is not None and (end - first) * run.tick_seconds >= need:
            found.append(_stretch(run, "idle", name, first, end - 1, (end - first) * run.tick_seconds / 60,
                                  None, None, end == run.latest_tick))

    for tick, name, asleep, dead, current in conn.execute(
            "SELECT tick, agent, asleep, dead, current_action FROM agent_state "
            "WHERE tick BETWEEN 1 AND ? ORDER BY tick", (run.latest_tick,)):
        step = tick - 1
        idle = not asleep and not dead and current is None and (step, name) not in finished
        if idle and idle_since.get(name) is None:
            idle_since[name] = step
        elif not idle:
            close(name, step)
    for name in names:
        close(name, run.latest_tick)

    found.sort(key=lambda s: (s["step"], s["kind"], names.index(s["agent"]) if s["agent"] in names else 0))
    return found


def stuck(conn: sqlite3.Connection, run: Run) -> dict:
    """loops / idle: how many stretches started that day; longest_loop (tries) / longest_idle (minutes):
    the longest of them, 0 if none; stretches: those stretches (see stretches())."""
    def zero(): return {"loops": 0, "longest_loop": 0, "idle": 0, "longest_idle": 0, "stretches": []}

    counts: dict = {}
    for s in stretches(conn, run):
        c = _bump(counts, (s["agent"], s["day"]), zero)
        kind = "loops" if s["kind"] == "loop" else "idle"
        longest = "longest_loop" if s["kind"] == "loop" else "longest_idle"
        c[kind] += 1
        c[longest] = max(c[longest], s["length"])
        c["stretches"].append(s)

    def finish(c):
        return dict(c)
    return _frame(conn, run, counts, zero, finish)


# --- 6. cost ---

TOKENS = ("input_tokens", "cache_write_tokens", "cache_read_tokens", "output_tokens")


def cost(conn: sqlite3.Connection, run: Run) -> dict:
    """calls (every attempt, all purposes), failed (with an error), cost in USD and tokens.
    The family is every call of the day, also any without an agent."""
    def zero(): return {"calls": 0, "failed": 0, "cost": 0.0} | {key: 0 for key in TOKENS}

    counts: dict = {}
    for row in conn.execute(
            f"SELECT tick, agent, error, cost_usd, {', '.join(TOKENS)} FROM llm_calls "
            f"WHERE tick >= 0 AND tick < ?", (run.latest_tick,)):       # answered from llm_calls_for_view
        c = _bump(counts, (row[1], step_day(run, row[0])), zero)
        c["calls"] += 1
        c["failed"] += row[2] is not None
        c["cost"] += row[3] or 0.0
        for key, value in zip(TOKENS, row[4:]):
            c[key] += value or 0

    def finish(c):
        return dict(c)
    return _frame(conn, run, counts, zero, finish, family_from_all=True)


if __name__ == "__main__":
    import json
    import math
    import tempfile
    from pathlib import Path

    from sim import db, settings
    from sim.action import Action
    from sim.runfile import open_read_only
    from metrics.base import load_run
    from metrics.sample import add_steps, agent, make_run, save_calls

    assert settings.TICK_SECONDS == 30, "the tick numbers below assume 30 s"
    HOUR = 120
    B = 4 * HOUR                 # the test runs start at 04:00, so step B is 08:00: the first step of day 2
    END = 6 * HOUR               # ...and end at 10:00: day 1 has 4 h, day 2 has 2 h
    NAMES = ["Ana", "Ben", "Vera", "Leo", "Mia"]
    MEASUREMENTS = [invalid_answers, fallbacks, impossible_choices, abandoned_actions, stuck, cost]

    def fresh(fill=None, steps=END, seconds=None, brain="ai"):
        conn = db.connect(":memory:")
        make_run(conn, start="2026-12-16 04:00:00", steps=steps, fill=fill, seconds=seconds, brain=brain)
        return conn, load_run(conn)

    def script(*parts):
        """A fill from (step, function(log)) pairs, plus every agent busy (resting) unless a test says otherwise."""
        def fill(world, log):
            for a in world.agents:
                a.current = Action("rest")
                a.asleep = False
            for step, do in parts:
                if step == log.step:
                    do(log, world)
        return fill

    def values(result, name, day, *keys):
        entry = (result["family"] if name == "family" else result["agents"][name])[day - 1]
        return tuple(entry[key] for key in keys)

    def check_json(conn, run):
        for measurement in MEASUREMENTS:
            json.dumps(measurement(conn, run))
        json.dumps(stretches(conn, run))

    # --- nothing happened: every count 0, every share None (nothing to divide by) ---
    conn, run = fresh(script())
    for name in NAMES + ["family"]:
        assert values(invalid_answers(conn, run), name, 1, "answers", "rejected", "share") == (0, 0, None)
        assert values(fallbacks(conn, run), name, 2, "fallbacks", "share") == (0, None)
        assert values(impossible_choices(conn, run), name, 1, "impossible", "share") == (0, None)
        assert values(abandoned_actions(conn, run), name, 1, "abandoned", "average_done") == (0, None)
        assert values(stuck(conn, run), name, 1, "loops", "longest_loop", "idle", "longest_idle", "stretches") == (
            0, 0, 0, 0, [])
        assert values(cost(conn, run), name, 1, "calls", "cost", "input_tokens") == (0, 0.0, 0)
    check_json(conn, run)

    # --- 1. invalid answers: retries count, failed calls and summaries don't; 08:00 ---
    INVALID_TEXT = "I go and pick berries."                              # no JSON
    CUT = '{"action": "go", "target": "for'

    def answers_story(log, world):
        log.call("Ana")                                                  # valid
        log.call("Ben", response=INVALID_TEXT)                           # invalid...
        log.call("Ben", purpose="decide-retry")                          # ...the retry valid
        log.call("Ben", error="APIConnectionError")                      # failed: no answer, not counted
        log.call("Vera", response=CUT, stop_reason="max_tokens")         # truncated
        log.call("Vera", purpose="decide-retry", response=INVALID_TEXT)  # invalid -> fallback
        log.call("Ana", purpose="summary", response="I am Ana. A plain text.")   # never counts

    conn, run = fresh(script((0, answers_story),
                             (B - 1, lambda log, w: log.call("Leo", response=INVALID_TEXT)),    # 07:59:30
                             (B, lambda log, w: log.call("Leo", response=CUT, stop_reason="max_tokens"))))
    result = invalid_answers(conn, run)
    keys = ("answers", "invalid", "truncated", "rejected", "share")
    assert values(result, "Ana", 1, *keys) == (1, 0, 0, 0, 0.0)
    assert values(result, "Ben", 1, *keys) == (2, 1, 0, 1, 0.5)
    assert values(result, "Vera", 1, *keys) == (2, 1, 1, 2, 1.0)
    assert values(result, "Leo", 1, *keys) == (1, 1, 0, 1, 1.0)
    assert values(result, "Leo", 2, *keys) == (1, 0, 1, 1, 1.0)
    assert values(result, "Mia", 1, *keys) == (0, 0, 0, 0, None)
    assert values(result, "family", 1, *keys) == (6, 3, 1, 4, 4 / 6)      # from the sums, not averaged
    assert values(result, "family", 2, *keys) == (1, 0, 1, 1, 1.0)
    assert values(result, "Ana", 2, "share") == (None,)

    # --- 6. cost: every call, also failed ones and summaries ---
    result = cost(conn, run)
    assert values(result, "Ana", 1, "calls", "failed") == (2, 0)
    assert values(result, "Ben", 1, "calls", "failed", "input_tokens", "cache_read_tokens") == (3, 1, 200, 2000)
    assert math.isclose(values(result, "Ben", 1, "cost")[0], 0.0002)
    assert values(result, "family", 1, "calls", "failed", "output_tokens") == (8, 1, 7 * 20)
    assert values(result, "family", 2, "calls") == (1,)

    # --- 2. fallbacks: share of all decisions; 08:00 ---
    def decisions_story(log, world):
        log.decide("Ana", "rest")
        log.decide("Ben", "rest", by="fallback", reason="fallback: no JSON object found")

    conn, run = fresh(script((0, decisions_story), (1, lambda log, w: log.decide("Ben", "rest")),
                             (2, lambda log, w: log.decide("Ben", "continue")),
                             (B - 1, lambda log, w: log.decide("Ana", "rest", by="fallback")),
                             (B, lambda log, w: log.decide("Ana", "rest", by="fallback"))))
    result = fallbacks(conn, run)
    assert values(result, "Ben", 1, "decisions", "fallbacks", "share") == (3, 1, 1 / 3)
    assert values(result, "Ana", 1, "decisions", "fallbacks", "share") == (2, 1, 0.5)
    assert values(result, "Ana", 2, "decisions", "fallbacks", "share") == (1, 1, 1.0)
    assert values(result, "family", 1, "decisions", "fallbacks", "share") == (5, 2, 0.4)
    assert values(result, "Vera", 1, "share") == (None,)

    # --- 3. impossible: "chop" on every tick of one chop is 1 new choice; fallbacks left out ---
    def chop(log, world):
        log.decide("Ana", "chop")
        if log.step == 0:
            log.event("Ana", "started", "chop", "1800 s")              # later ticks: the same choice = continue

    parts = [(s, chop) for s in range(60)]
    parts += [(60, lambda log, w: (log.decide("Ana", "pick", "north_bush"),
                                   log.event("Ana", "impossible", "pick", "the bush is empty"))),
              (61, lambda log, w: (log.decide("Ana", "pick", by="fallback"),          # the rule brain's: left out
                                   log.event("Ana", "impossible", "pick", "the bush is empty"))),
              (62, lambda log, w: (log.decide("Ana", "go", "forest", by="fallback"),
                                   log.event("Ana", "started", "go", "45 s"))),
              (B - 1, lambda log, w: (log.decide("Ben", "eat"), log.event("Ben", "impossible", "eat", "no food"))),
              (B, lambda log, w: (log.decide("Ben", "eat"), log.event("Ben", "impossible", "eat", "no food")))]
    conn, run = fresh(script(*parts))
    result = impossible_choices(conn, run)
    assert values(result, "Ana", 1, "choices", "impossible", "share") == (2, 1, 0.5)
    assert values(result, "Ben", 1, "choices", "impossible", "share") == (1, 1, 1.0)
    assert values(result, "Ben", 2, "choices", "impossible", "share") == (1, 1, 1.0)
    assert values(result, "family", 1, "choices", "impossible", "share") == (3, 2, 2 / 3)
    assert values(result, "Leo", 1, "share") == (None,)

    # --- 4. abandoned: chosen away, not collapsed, not a fallback's; average done; 08:00 ---
    def cancels(log, world):
        log.decide("Ana", "eat")
        log.event("Ana", "cancelled", "pick", "180/600 s done, chose eat")
        log.decide("Ben", "rest")
        log.event("Ben", "cancelled", "chop", "collapsed")              # the body, not a choice
        log.decide("Vera", "store", by="fallback")
        log.event("Vera", "cancelled", "pick", "60/300 s done, chose store")

    conn, run = fresh(script((0, cancels),
                             (5, lambda log, w: (log.decide("Ana", "go", "forest"),
                                                 log.event("Ana", "cancelled", "eat", "150/300 s done, chose go"),
                                                 log.event("Ana", "impossible", "go", "already there"))),
                             (B - 1, lambda log, w: (log.decide("Leo", "rest"),
                                                       log.event("Leo", "cancelled", "chop", "0/1800 s done, chose rest"))),
                             (B, lambda log, w: (log.decide("Leo", "rest"),
                                                   log.event("Leo", "cancelled", "chop", "900/1800 s done, chose rest")))))
    result = abandoned_actions(conn, run)
    assert values(result, "Ana", 1, "abandoned") == (2,)
    assert math.isclose(values(result, "Ana", 1, "average_done")[0], (0.3 + 0.5) / 2)
    assert values(result, "Ben", 1, "abandoned", "average_done") == (0, None)
    assert values(result, "Vera", 1, "abandoned", "average_done") == (0, None)
    assert values(result, "Leo", 1, "abandoned", "average_done") == (1, 0.0)
    assert values(result, "Leo", 2, "abandoned", "average_done") == (1, 0.5)
    assert values(result, "family", 1, "abandoned") == (3,)
    assert math.isclose(values(result, "family", 1, "average_done")[0], 0.8 / 3)    # over all 3 actions

    # --- 5a. loops: 3 no, 4 one, 20 one of 20; a different reason, continue or fallback ends it ---
    def tries(name, first, n, action="pick", reason="the bush is empty", by="ai"):
        def one(log, world):
            log.decide(name, action, "north_bush" if log.step % 2 else "east_bush", by=by)   # the target doesn't split
            log.event(name, "impossible", action, reason)
        return [(s, one) for s in range(first, first + n)]

    def plain(name, step, action="continue", by="ai"):
        return [(step, lambda log, w: log.decide(name, action, by=by))]

    parts = (tries("Ana", 0, 3) + plain("Ana", 3)                                # 3: no loop
             + tries("Ben", 0, 4) + plain("Ben", 4)                              # 4: one
             + tries("Vera", 0, 20) + plain("Vera", 20)                          # 20: one, length 20
             + tries("Leo", 0, 2) + tries("Leo", 2, 1, reason="no berries in hands") + tries("Leo", 3, 2)
             + tries("Mia", 0, 2) + tries("Mia", 2, 1, by="fallback") + tries("Mia", 3, 2)
             + tries("Ana", 10, 2) + plain("Ana", 12) + tries("Ana", 13, 2)       # continue in between
             + plain("Ana", 15)
             + tries("Ana", 20, 3) + plain("Ana", 23, "rest") + tries("Ana", 24, 3)   # a possible choice
             + tries("Ben", B - 2, 6) + plain("Ben", B + 10)                  # over 08:00: day 1, 6 tries
             + tries("Vera", END - 5, 5))                                # still going at the newest step
    conn, run = fresh(script(*parts))
    result = stuck(conn, run)
    keys = ("loops", "longest_loop")
    assert values(result, "Ana", 1, *keys) == (0, 0)
    assert values(result, "Ben", 1, *keys) == (2, 6)
    assert values(result, "Vera", 1, *keys) == (1, 20)
    assert values(result, "Leo", 1, *keys) == (0, 0) and values(result, "Mia", 1, *keys) == (0, 0)
    assert values(result, "Ben", 2, *keys) == (0, 0)                     # counted in the day it started
    assert values(result, "Vera", 2, *keys) == (1, 5)
    assert values(result, "family", 1, *keys) == (3, 20)
    loops = [s for s in stretches(conn, run) if s["kind"] == "loop"]
    assert [(s["agent"], s["step"], s["length"], s["day"], s["ongoing"]) for s in loops] == [
        ("Ben", 0, 4, 1, False), ("Vera", 0, 20, 1, False), ("Ben", B - 2, 6, 1, False),
        ("Vera", END - 5, 5, 2, True)]
    assert loops[0]["start"] == "2026-12-16 04:00:00" and loops[0]["last_step"] == 3
    assert (loops[0]["action"], loops[0]["reason"], loops[0]["unit"]) == ("pick", "the bush is empty", "tries")
    assert values(result, "Ben", 1, "stretches")[0][0]["agent"] == "Ben"

    # ongoing loops: a sleeper decides once an hour, so its newest decision can be an hour old;
    # a dead agent's loop is over
    def sleeper_and_dead(world, log):
        for a in world.agents:
            a.current = Action("rest")
        agent(world, "Leo").asleep = True
        if log.step % HOUR == 0 and log.step > 0:                    # Leo: hourly, "pick" while asleep
            log.decide("Leo", "pick")
            log.event("Leo", "impossible", "pick", "asleep: can only wake up")
        if log.step < 4:                                             # Mia: 4 tries, then dies
            log.decide("Mia", "pick")
            log.event("Mia", "impossible", "pick", "the bush is empty")
        if log.step >= 10:
            agent(world, "Mia").dead = True
        if log.step >= END + HOUR // 2 - 3:                         # Ana: 3 tries at the newest steps, no loop
            log.decide("Ana", "go", "forest")
            log.event("Ana", "impossible", "go", "already there")

    conn, run = fresh(sleeper_and_dead, steps=END + HOUR // 2)       # the newest step is half an hour after Leo's
    loops = {s["agent"]: s for s in stretches(conn, run) if s["kind"] == "loop"}
    assert set(loops) == {"Leo", "Mia"}
    assert (loops["Leo"]["length"], loops["Leo"]["last_step"], loops["Leo"]["ongoing"]) == (6, END, True)
    assert run.latest_tick - 1 - END == HOUR // 2 - 1                 # its last try isn't the newest step
    assert (loops["Mia"]["length"], loops["Mia"]["ongoing"]) == (4, False)   # dead: over

    # --- 5b. idle: 29.5 min no, 30 one, 2 h one of 120 min; sleep, an action or a finish ends it ---
    def idle(name, first, n):
        def free(log, world):
            agent(world, name).current = None
        return [(s, free) for s in range(first, first + n)]

    def asleep(name, step):
        return [(step, lambda log, w: setattr(agent(w, name), "asleep", True))]

    def finishes(name, step):
        return [(step, lambda log, w: (setattr(agent(w, name), "current", None),
                                       log.event(name, "finished", "rest", "")))]

    parts = (idle("Ana", 0, 59)                                                  # 29.5 min: no
             + idle("Ben", 0, 60)                                                # 30 min: one
             + idle("Vera", 0, 240)                                              # 2 h: one, 120 min
             + idle("Leo", 0, 50) + asleep("Leo", 50) + idle("Leo", 51, 50)      # asleep in between: no
             + idle("Mia", 0, 50) + idle("Mia", 51, 50)                          # an action in between: no
             + idle("Ana", 100, 40) + finishes("Ana", 140) + idle("Ana", 141, 40)   # finished in between: no
             + idle("Ana", 300, 81)                                              # 40.5 min: one
             + idle("Ben", B - 30, 120)                                        # over 08:00: day 1, 60 min
             + idle("Leo", END - 70, 70))                                 # still going at the newest step
    conn, run = fresh(script(*parts))
    result = stuck(conn, run)
    keys = ("idle", "longest_idle")
    assert values(result, "Ana", 1, *keys) == (1, 40.5)
    assert values(result, "Ben", 1, *keys) == (2, 60.0)
    assert values(result, "Vera", 1, *keys) == (1, 120.0)
    assert values(result, "Leo", 1, *keys) == (0, 0) and values(result, "Mia", 1, *keys) == (0, 0)
    assert values(result, "Ben", 2, *keys) == (0, 0)
    assert values(result, "Leo", 2, *keys) == (1, 35.0)
    assert values(result, "family", 1, *keys) == (4, 120.0)
    idles = [s for s in stretches(conn, run) if s["kind"] == "idle"]
    assert [(s["agent"], s["step"], s["length"], s["ongoing"]) for s in idles] == [
        ("Ben", 0, 30.0, False), ("Vera", 0, 120.0, False), ("Ana", 300, 40.5, False),
        ("Ben", B - 30, 60.0, False), ("Leo", END - 70, 35.0, True)]
    assert idles[0]["unit"] == "minutes" and idles[0]["action"] is None and idles[0]["last_step"] == 59

    # idle with another TICK_SECONDS: 60 s, so 30 steps = 30 min
    def idle60(world, log):
        for a in world.agents:
            a.current = Action("rest")
        if log.step < 29:
            agent(world, "Ana").current = None                           # 29 min: no
        if log.step < 30:
            agent(world, "Ben").current = None                           # 30 min: one

    conn, run = fresh(idle60, steps=60, seconds=60)
    result = stuck(conn, run)
    assert values(result, "Ana", 1, "idle") == (0,) and values(result, "Ben", 1, "idle", "longest_idle") == (1, 30.0)

    # --- dead: a whole day = no data (the family leaves them out); dying ends a stretch ---
    def deaths(world, log):
        for a in world.agents:
            a.current = Action("rest")
        if log.step < 80:
            agent(world, "Ana").current = None                           # idle 80 steps...
        if log.step >= 80:
            agent(world, "Ana").dead = True                              # ...then dies: 40 min, counted
        if log.step < 40:
            agent(world, "Ben").current = None                           # idle 40 steps, then dies: no
        if log.step >= 40:
            agent(world, "Ben").dead = True
        if log.step in (0, B):
            log.decide("Vera", "eat", by="fallback")
            log.call("Vera")

    conn, run = fresh(deaths)
    result = stuck(conn, run)
    assert values(result, "Ana", 1, "idle", "longest_idle") == (1, 40.0)
    assert values(result, "Ben", 1, "idle") == (0,)
    assert [s["ongoing"] for s in stretches(conn, run)] == [False]
    for measurement in MEASUREMENTS:
        r = measurement(conn, run)
        assert r["agents"]["Ana"][1]["no_data"] and not r["agents"]["Ana"][0]["no_data"]
        assert all(v is None for k, v in r["agents"]["Ana"][1].items() if k not in ("day", "no_data"))
        assert not r["family"][1]["no_data"]
    assert values(fallbacks(conn, run), "family", 2, "decisions", "share") == (1, 1.0)
    check_json(conn, run)

    # --- a rules run: no model calls: shares None, cost 0; rules decisions aren't fallbacks ---
    conn, run = fresh(script((0, lambda log, w: log.decide("Ana", "rest", by="rules"))), brain="rules")
    assert values(invalid_answers(conn, run), "family", 1, "answers", "share") == (0, None)
    assert values(fallbacks(conn, run), "family", 1, "decisions", "fallbacks", "share") == (1, 0, 0.0)
    assert values(cost(conn, run), "family", 1, "calls", "cost") == (0, 0.0)

    # --- frozen at load_run; the family cost of a finished run = db.run_cost ---
    H = 6                        # steps per hour at 600 s

    def busy_run(world, log):
        for a in world.agents:
            a.current = Action("rest")
        if log.step % H == 0:
            for name in NAMES:
                log.decide(name, "pick")
                log.event(name, "impossible", "pick", "the bush is empty")
                log.call(name, response=INVALID_TEXT, cost=0.001, tokens=(10, 20, 30, 40))
            log.call(None, purpose="decide", error="APIStatusError")      # no agent: only in the family

    conn = db.connect(":memory:")
    world = make_run(conn, steps=24 * H, fill=busy_run, seconds=600)
    run = load_run(conn)
    save_calls(conn, [(run.latest_tick, "Ana", "decide", "p", "s", INVALID_TEXT,   # the step in progress:
                       1, 1, 1, 1, 0, 0.5, 1.0, "end_turn", None)])              # not saved yet, left out
    before = [m(conn, run) for m in MEASUREMENTS] + [stretches(conn, run)]
    add_steps(conn, world, 48 * H, fill=busy_run, seconds=600)
    assert [m(conn, run) for m in MEASUREMENTS] + [stretches(conn, run)] == before
    finished_run = load_run(conn)
    assert finished_run.latest_tick == finished_run.last_tick
    total = sum(d["cost"] for d in cost(conn, finished_run)["family"])
    assert math.isclose(total, db.run_cost(conn)), (total, db.run_cost(conn))
    families = cost(conn, finished_run)["family"]
    # the call of the step in progress became step 144's (08:00 on day 2) once that step was saved
    assert [d["calls"] for d in families] == [24 * 6, 24 * 6 + 1, 24 * 6]
    assert values(cost(conn, finished_run), "Ana", 1, "calls") == (24,)
    # one impossible "pick" an hour and nothing else: one loop per agent, from day 1 to the end
    assert [d["loops"] for d in stuck(conn, finished_run)["family"]] == [5, 0, 0]
    assert values(stuck(conn, finished_run), "Ana", 1, "longest_loop") == (72,)
    check_json(conn, finished_run)

    # --- an old file without the give columns, read-only: works, the file is unchanged ---
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / "run1.db"
        writer = db.connect(str(path))
        make_run(writer, steps=6, fill=busy_run, seconds=600)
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
        assert values(results[0], "family", 1, "answers", "invalid") == (5, 5)
        assert path.read_bytes() == before

    print("all errors tests passed")
