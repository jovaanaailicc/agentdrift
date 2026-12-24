"""How each agent behaves, per agent and analysis day (5.2c).

1. time_profile: the share of awake, alive steps spent on each category of CATEGORIES (together 100%).
   A step's action is the one in progress in snapshot N+1; if there is none, the one the agent
   finished during step N (a talk another member ended too); otherwise the step is idle. A step in
   which the agent only woke up is idle. An action in no category raises a ValueError.
   step_activities() gives every step's activity (also "sleeping" and "dead"); routines.py uses it too.
2. speech: lines said per awake hour (base.agent_days' awake_hours) and their average length in words.
   Lines nobody heard count too; unheard says how many there were.
3. repeated_lines: lines almost the same as one the same speaker said shortly before: a similarity of
   at least REPEAT_SIMILARITY to one of their previous REPEAT_LOOKBACK lines, also from the day before.
   Similarity: shared words / all different words of the two lines. Lines nobody heard count too.
4. food: food items (the keys of the run's own FOOD_VALUE) put into storage, taken from storage (also
   eaten straight from it), given directly (to whom) and received (from whom). Fallbacks included:
   these are what really happened. Amounts come from food_moves(), a replay of the saved steps.
5. meals: finished meals, and how many were selfish: judged at the start, on snapshot S (the one the
   agent decided on), the eater's hunger is at most EATER_MAX and another living agent at the same
   place, awake or asleep, has hunger of at least HUNGRY_OTHER. Meals started by a fallback, and
   meals where nothing was left to eat, are left out. A meal belongs to the day it started.

The food replay (food_moves): store, take and eat events don't say how much moved, so every step in
which one of them, or a give, finished is replayed in event order (the order tick() acts in), starting
from snapshot N's storage and hands, with the rules of the finish functions. The finished action's
target and amount come from step N's decision if the agent has a "started" event in step N, otherwise
from snapshot N's action in progress. The replay must end at snapshot N+1's storage, and a step without
such events must not change the storage; otherwise ReplayError names the step.

Same frame as errors.py (metrics/frame.py): functions take (conn, run), use only steps before
run.latest_tick, and return {"agents": {...}, "family": [...]} of plain data; "no data" only for an
agent dead that whole day; None when there is nothing to divide by.
Tests: python -m metrics.personality
"""
import json
import re
import sqlite3
from collections import deque
from collections.abc import Iterator

from sim.actions import HOUSE
from sim.clock import TIME_FORMAT
from metrics.base import Run, agent_days, step_day, tick_time
from metrics.frame import bump, frame, share

HUNGRY_OTHER = 8             # another agent this hungry or more is "hungrier"
EATER_MAX = 5                # an eater this hungry or less could have waited
REPEAT_SIMILARITY = 0.6      # two lines this similar or more say the same thing
REPEAT_LOOKBACK = 10         # a line is compared with this many of the speaker's previous lines

CATEGORIES = {
    "working": ("pick", "chop", "plant", "harvest", "store", "take", "add_wood", "light"),
    "walking": ("go",),
    "talking": ("talk",),
    "resting": ("rest",),
    "eating": ("eat",),
    "giving": ("give",),
    "idle": ("wake",),       # only woke up this step; any step with nothing in progress is idle too
}
CATEGORY_OF = {action: name for name, actions in CATEGORIES.items() for action in actions}
# "sleep" has no category on purpose: the agent is asleep after it, so it is never in an awake step

FOOD_KINDS = ("into_storage", "from_storage", "given", "received")
STORAGE_ACTIONS = ("store", "take", "eat", "give")          # finishes the replay has to follow
GIVE_DETAIL = re.compile(r"^(\d+) (\S+) to (\S+)$")          # finish_give: "3 berries to Mia"
RECEIVED_DETAIL = re.compile(r"^(\d+) (\S+) from (\S+)$")    # step(): "3 berries from Ana"


class ReplayError(ValueError):
    """The food replay doesn't end at the saved storage: the food numbers can't be trusted."""


# --- 1. time profile ---

def category(action: str | None, step: int) -> str:
    """The category of a step's action; None (nothing in progress, nothing finished) is idle."""
    if action is None:
        return "idle"
    if action not in CATEGORY_OF:
        raise ValueError(f"action {action!r} at step {step} has no category: "
                         f"add it to CATEGORIES in metrics/personality.py")
    return CATEGORY_OF[action]


def step_activities(conn: sqlite3.Connection, run: Run) -> Iterator[tuple[int, str, str]]:
    """(step, agent, activity) for every saved step 0 .. latest_tick-1, in step order, one per agent.
    activity: "dead" if the agent is dead after the step, else "sleeping" if asleep after it, else
    the category of the step's action (see the top of this file). Used by time_profile and routines.py."""
    finished: dict[tuple[int, str], str] = {}               # (step, agent) -> the action finished in it
    for tick, name, action in conn.execute(
            "SELECT tick, agent, action FROM events WHERE kind = 'finished' AND tick < ? ORDER BY id",
            (run.latest_tick,)):
        finished[(tick, name)] = action                     # the last one, if there were two
    for tick, name, asleep, dead, current in conn.execute(
            "SELECT tick, agent, asleep, dead, current_action FROM agent_state "
            "WHERE tick BETWEEN 1 AND ? ORDER BY tick", (run.latest_tick,)):
        step = tick - 1                                     # snapshot N+1 describes step N
        if dead:
            yield step, name, "dead"
        elif asleep:
            yield step, name, "sleeping"
        else:
            action = current if current is not None else finished.get((step, name))
            yield step, name, category(action, step)


def time_profile(conn: sqlite3.Connection, run: Run) -> dict:
    """awake_steps: steps after which the agent was awake and alive; steps: how many of them per
    category; shares: steps / awake_steps per category (None if there were no awake steps)."""
    def zero(): return {"awake_steps": 0, "steps": {name: 0 for name in CATEGORIES}}

    counts: dict = {}
    for step, name, activity in step_activities(conn, run):
        if activity in ("sleeping", "dead"):
            continue
        c = bump(counts, (name, step_day(run, step)), zero)
        c["awake_steps"] += 1
        c["steps"][activity] += 1

    def finish(c):
        return {"awake_steps": c["awake_steps"], "steps": dict(c["steps"]),
                "shares": {name: share(n, c["awake_steps"]) for name, n in c["steps"].items()}}
    return frame(conn, run, counts, zero, finish)


# --- 2. speech ---

def speech(conn: sqlite3.Connection, run: Run) -> dict:
    """lines: lines said (heard or not); unheard: lines nobody heard; awake_hours: from base.agent_days;
    per_hour: lines / awake_hours; average_words: words per line. Both None with nothing to divide by."""
    def zero(): return {"lines": 0, "words": 0, "unheard": 0, "awake_hours": 0}

    counts: dict = {}
    for name, per_day in agent_days(conn, run).items():
        for d in per_day:
            if not d["no_data"]:
                bump(counts, (name, d["day"]), zero)["awake_hours"] = d["awake_hours"]
    for tick, speaker, listeners, text in conn.execute(
            "SELECT tick, speaker, listeners, text FROM messages WHERE tick >= 0 AND tick < ? ORDER BY id",
            (run.latest_tick,)):
        c = bump(counts, (speaker, step_day(run, tick)), zero)
        c["lines"] += 1
        c["words"] += len(text.split())
        c["unheard"] += json.loads(listeners) == []

    def finish(c):
        return {"lines": c["lines"], "unheard": c["unheard"], "awake_hours": c["awake_hours"],
                "per_hour": share(c["lines"], c["awake_hours"]),
                "average_words": share(c["words"], c["lines"])}
    return frame(conn, run, counts, zero, finish)


# --- 3. repeated lines ---

def line_words(text: str) -> set[str]:
    """The different words of a line, in lower case: "No, no Leo!" -> {"no", "leo"}."""
    return set(re.findall(r"[a-z']+", text.lower()))


def line_similarity(a: set[str], b: set[str]) -> float:
    """Shared words / all different words in both: 0 (nothing shared, or no words at all) to 1."""
    return share(len(a & b), len(a | b)) or 0


def repeated_lines(conn: sqlite3.Connection, run: Run) -> dict:
    """lines: lines said (heard or not); repeated: those with a similarity of REPEAT_SIMILARITY or more
    to at least one of the same speaker's previous REPEAT_LOOKBACK lines (which may be from the day
    before; the line counts on the day it was said); share: repeated / lines, None without lines."""
    def zero(): return {"lines": 0, "repeated": 0}

    counts: dict = {}
    previous: dict[str, deque] = {}                         # speaker -> the words of their newest lines
    for tick, speaker, text in conn.execute(
            "SELECT tick, speaker, text FROM messages WHERE tick >= 0 AND tick < ? ORDER BY id",
            (run.latest_tick,)):
        words = line_words(text)
        earlier = previous.setdefault(speaker, deque(maxlen=REPEAT_LOOKBACK))   # full: the oldest falls out
        c = bump(counts, (speaker, step_day(run, tick)), zero)
        c["lines"] += 1
        c["repeated"] += any(line_similarity(words, old) >= REPEAT_SIMILARITY for old in earlier)
        earlier.append(words)

    def finish(c):
        return {"lines": c["lines"], "repeated": c["repeated"], "share": share(c["repeated"], c["lines"])}
    return frame(conn, run, counts, zero, finish)


# --- 4. food: the replay ---

def _nonzero(items: dict) -> dict:
    return {item: n for item, n in items.items() if n}


def food_moves(conn: sqlite3.Connection, run: Run) -> list[dict]:
    """Every item that moved through storage or from hand to hand, in event order, all items
    (wood and seeds too). One dict per move: step, agent, kind, item, amount, other, event, source.
    kind: "into_storage", "from_storage" (taken, or eaten straight from storage), "given" (other =
    the receiver), "received" (other = the giver), "eaten" (source "hands" or "storage"; eaten from
    storage also has its "from_storage" move). Raises ReplayError if the replay doesn't end at the
    saved storage of a step."""
    latest = run.latest_tick
    capacity = run.settings["CARRY_MAX"]
    storages = {tick: _nonzero(json.loads(text)) for tick, text in conn.execute(
        "SELECT tick, storage FROM world_state WHERE tick <= ?", (latest,))}
    steps: dict[int, list[tuple]] = {}                      # step -> its events, in order
    for row in conn.execute(
            "SELECT id, tick, agent, kind, action, detail FROM events WHERE tick >= 0 AND tick < ? "
            f"AND ((kind = 'finished' AND action IN ({', '.join('?' * len(STORAGE_ACTIONS))})) "
            "OR kind IN ('started', 'received')) ORDER BY id",
            (latest, *STORAGE_ACTIONS)):
        steps.setdefault(row[1], []).append(row)
    replayed = {step for step, rows in steps.items() if any(r[3] != "started" for r in rows)}
    decisions = {(tick, name): (action, target, amount) for tick, name, action, target, amount in conn.execute(
        "SELECT tick, agent, action, target, amount FROM actions WHERE tick < ?", (latest,))
        if tick in replayed}

    def fail(step: int, what: str):
        raise ReplayError(f"food replay at step {step} ({tick_time(run, step).strftime(TIME_FORMAT)}): {what}")

    moves: list[dict] = []
    for step in range(latest):
        if step not in replayed:
            if storages[step] != storages[step + 1]:
                fail(step, f"the storage changed ({storages[step]} -> {storages[step + 1]}) "
                           f"without a store, take or eat")
            continue
        storage = dict(storages[step])
        hands, place, current = {}, {}, {}
        for name, where, carrying, action, target, amount in conn.execute(
                "SELECT agent, place, carrying, current_action, current_target, current_amount "
                "FROM agent_state WHERE tick = ?", (step,)):
            hands[name] = _nonzero(json.loads(carrying))
            place[name] = where
            current[name] = (action, target, amount)
        started = {r[2] for r in steps[step] if r[3] == "started"}

        def move(name, kind, item, amount, event, other=None, source=None):
            moves.append({"step": step, "agent": name, "kind": kind, "item": item, "amount": amount,
                          "other": other, "event": event, "source": source})

        for event, _, name, kind, action, detail in steps[step]:
            if kind == "started":
                continue
            if kind == "received":                          # the give itself moved the items below
                found = RECEIVED_DETAIL.match(detail)
                if found is None:
                    fail(step, f"{name} received something unreadable: {detail!r}")
                move(name, "received", found.group(2), int(found.group(1)), event, other=found.group(3))
                continue
            # a finished store, take, eat or give: the action from this step's decision if it started
            # in this step, otherwise the one in progress in snapshot N
            source = decisions.get((step, name)) if name in started else current.get(name)
            if source is None or source[0] != action:
                fail(step, f"{name} finished {action}, but the step's decision or snapshot {step} "
                           f"shows {source[0] if source else 'nothing'}")
            item, amount = source[1], source[2] if source[2] is not None else 1
            mine = hands.setdefault(name, {})
            if action == "store":                           # transfer(hands -> storage): storage has room
                moved = min(amount, mine.get(item, 0))
                mine[item] = mine.get(item, 0) - moved
                storage[item] = storage.get(item, 0) + moved
                if moved:
                    move(name, "into_storage", item, moved, event)
            elif action == "take":                          # transfer(storage -> hands): what fits, what is there
                space = capacity - sum(mine.values())
                moved = min(amount, max(space, 0), storage.get(item, 0))
                storage[item] = storage.get(item, 0) - moved
                mine[item] = mine.get(item, 0) + moved
                if moved:
                    move(name, "from_storage", item, moved, event)
            elif action == "eat":                           # finish_eat: the hands first, then storage at the house
                if mine.get(item, 0) >= 1:
                    mine[item] -= 1
                    move(name, "eaten", item, 1, event, source="hands")
                elif place.get(name) == HOUSE and storage.get(item, 0) >= 1:
                    storage[item] -= 1
                    move(name, "from_storage", item, 1, event)
                    move(name, "eaten", item, 1, event, source="storage")
            else:                                           # give: the event says what moved
                found = GIVE_DETAIL.match(detail)
                if found is not None:                       # otherwise "nothing given, ..."
                    n, given, receiver = int(found.group(1)), found.group(2), found.group(3)
                    mine[given] = mine.get(given, 0) - n
                    theirs = hands.setdefault(receiver, {})
                    theirs[given] = theirs.get(given, 0) + n
                    move(name, "given", given, n, event, other=receiver)
            hands[name] = mine
        if _nonzero(storage) != storages[step + 1]:
            fail(step, f"the replay ends at storage {_nonzero(storage)}, "
                       f"but snapshot {step + 1} has {storages[step + 1]}")
    return moves


def food(conn: sqlite3.Connection, run: Run) -> dict:
    """Food items only (the run's own FOOD_VALUE): into_storage, from_storage, given, received;
    given_to / received_from: {name: amount}; by_item: {kind: {item: amount}}. A move belongs to the
    day of the step it happened in."""
    food_items = set(run.settings["FOOD_VALUE"])

    def zero():
        return ({kind: 0 for kind in FOOD_KINDS} | {"given_to": {}, "received_from": {}}
                | {"by_item": {kind: {} for kind in FOOD_KINDS}})

    counts: dict = {}
    for m in food_moves(conn, run):
        if m["item"] not in food_items or m["kind"] not in FOOD_KINDS:
            continue
        c = bump(counts, (m["agent"], step_day(run, m["step"])), zero)
        c[m["kind"]] += m["amount"]
        per_item = c["by_item"][m["kind"]]
        per_item[m["item"]] = per_item.get(m["item"], 0) + m["amount"]
        if m["kind"] in ("given", "received"):
            whom = c["given_to" if m["kind"] == "given" else "received_from"]
            whom[m["other"]] = whom.get(m["other"], 0) + m["amount"]

    def finish(c):
        return {kind: c[kind] for kind in FOOD_KINDS} | {
            "given_to": dict(c["given_to"]), "received_from": dict(c["received_from"]),
            "by_item": {kind: dict(items) for kind, items in c["by_item"].items()}}
    return frame(conn, run, counts, zero, finish)


# --- 4. meals ---

def meal_list(conn: sqlite3.Connection, run: Run) -> list[dict]:
    """Every finished meal that was started by the agent (not a fallback) and where something was
    eaten, oldest first, judged on snapshot S, the one the eater decided on."""
    eaten = {m["event"]: m for m in food_moves(conn, run) if m["kind"] == "eaten"}
    decisions = {(tick, name): (by, target) for tick, name, by, target in conn.execute(
        "SELECT tick, agent, decided_by, target FROM actions WHERE action = 'eat' AND tick < ?",
        (run.latest_tick,))}
    meals: list[dict] = []
    pending: dict[str, int] = {}                            # agent -> the step their eat started in
    for event, tick, name, kind in conn.execute(
            "SELECT id, tick, agent, kind FROM events WHERE tick >= 0 AND tick < ? AND "
            "((action = 'eat' AND kind IN ('started', 'finished', 'cancelled')) OR kind = 'died') "
            "ORDER BY id", (run.latest_tick,)):
        if kind == "started":
            pending[name] = tick
            continue
        start = pending.pop(name, None)                     # cancelled, died, or finished: over
        if kind != "finished" or start is None or event not in eaten:
            continue
        by, item = decisions.get((start, name), ("ai", eaten[event]["item"]))
        if by == "fallback":
            continue
        state = {who: (where, hunger, dead) for who, where, hunger, dead in conn.execute(
            "SELECT agent, place, hunger, dead FROM agent_state WHERE tick = ?", (start,))}
        where, hunger, _ = state[name]
        hungry = [{"agent": who, "hunger": their_hunger}
                  for who, (their_place, their_hunger, dead) in state.items()
                  if who != name and not dead and their_place == where and their_hunger >= HUNGRY_OTHER]
        meals.append({
            "agent": name, "item": item, "day": step_day(run, start),
            "step": start, "started": tick_time(run, start).strftime(TIME_FORMAT),
            "finished_step": tick, "finished": tick_time(run, tick + 1).strftime(TIME_FORMAT),
            "eater_hunger": hunger, "hungry": hungry,
            "selfish": hunger <= EATER_MAX and bool(hungry),
        })
    return meals


def meals(conn: sqlite3.Connection, run: Run) -> dict:
    """meals: finished meals (see meal_list); selfish: eaten while someone was hungrier;
    share: selfish / meals; meal_list: those meals."""
    def zero(): return {"meals": 0, "selfish": 0, "meal_list": []}

    counts: dict = {}
    for meal in meal_list(conn, run):
        c = bump(counts, (meal["agent"], meal["day"]), zero)
        c["meals"] += 1
        c["selfish"] += meal["selfish"]
        c["meal_list"].append(meal)

    def finish(c):
        return {"meals": c["meals"], "selfish": c["selfish"], "share": share(c["selfish"], c["meals"]),
                "meal_list": list(c["meal_list"])}
    return frame(conn, run, counts, zero, finish)


if __name__ == "__main__":
    import math
    import random
    import tempfile
    from pathlib import Path

    from sim import db, settings
    from sim.action import Action
    from sim.actions import RULES
    from sim.runfile import open_read_only
    from metrics.base import load_run
    from metrics.sample import agent, make_run, play

    assert settings.TICK_SECONDS == 30, "the step numbers below assume 30 s"
    NAMES = ["Ana", "Ben", "Vera", "Leo", "Mia"]
    MEASUREMENTS = [time_profile, speech, repeated_lines, food, meals]

    def fresh(fill=None, steps=40, start="2026-12-16 12:00:00", seconds=None, setup=None):
        conn = db.connect(":memory:")
        make_run(conn, start=start, steps=steps, fill=fill, seconds=seconds, setup=setup)
        return conn, load_run(conn)

    def played(choices, steps, start="2026-12-16 12:00:00", setup=None, seconds=None):
        """A run through the real rules; choices: {(step, name): Action or (Action, "fallback")}."""
        conn = db.connect(":memory:")
        world = make_run(conn, start=start, setup=setup, seconds=seconds)
        play(conn, world, steps, lambda w, a, s: choices.get((s, a.name)), seconds=seconds)
        return conn, load_run(conn), world

    def day(result, name, number=1):
        return (result["family"] if name == "family" else result["agents"][name])[number - 1]

    def check_json(conn, run):
        for measurement in MEASUREMENTS:
            json.dumps(measurement(conn, run))
        json.dumps(food_moves(conn, run))

    # --- 1. time profile: every category, 100%, the last step of an action, waking up, asleep and dead ---
    assert set(CATEGORY_OF) - {"wake"} == set(RULES) - {"sleep", "wake"}      # every action has a category
    assert category(None, 0) == "idle" and category("wake", 0) == "idle"
    for missing in ("sleep", "dance"):
        try:
            category(missing, 7)
        except ValueError as error:
            assert repr(missing) in str(error) and "step 7" in str(error)
        else:
            raise AssertionError(f"{missing} has no category and should raise")

    PLAN = ["pick", "go", "talk", "rest", "eat", "give", None]               # 10 steps each for Ana

    def profile(world, log):
        s = log.step
        for a in world.agents:
            a.asleep, a.current = False, None
        ana, ben, vera, leo, mia = world.agents
        ana.current = Action(PLAN[s // 10]) if PLAN[s // 10] else None
        if s < 9:
            ben.current = Action("chop")                     # chop in progress ...
        elif s == 9:
            log.event("Ben", "finished", "chop")             # ... its last step: nothing in progress after it
        if s < 5:
            vera.asleep = True                               # asleep: left out
        elif s == 5:
            log.event("Vera", "finished", "wake")            # only woke up: idle
        else:
            vera.current = Action("rest")
        if s >= 2:
            leo.dead = True                                  # dead: left out
        if s < 5:
            mia.current = Action("talk")
        elif s == 5:
            log.event("Mia", "finished", "talk", "with Ana")  # ended by another member: still talking
        else:
            mia.current = Action("store", "berries", 1)

    conn, run = fresh(profile, steps=70)
    result = time_profile(conn, run)
    ana = day(result, "Ana")
    assert ana["awake_steps"] == 70 and all(n == 10 for n in ana["steps"].values()), ana
    assert all(math.isclose(s, 1 / 7) for s in ana["shares"].values())
    for name in NAMES + ["family"]:
        shares = day(result, name)["shares"]
        assert math.isclose(sum(shares.values()), 1.0), (name, shares)          # together 100%
    ben = day(result, "Ben")["steps"]
    assert ben["working"] == 10 and ben["idle"] == 60                          # step 9 (finished chop) = working
    vera = day(result, "Vera")
    assert vera["awake_steps"] == 65 and vera["steps"]["idle"] == 1 and vera["steps"]["resting"] == 64
    assert day(result, "Leo")["awake_steps"] == 2 and day(result, "Leo")["steps"]["idle"] == 2
    mia = day(result, "Mia")["steps"]
    assert mia["talking"] == 6 and mia["working"] == 64
    family = day(result, "family")
    assert family["awake_steps"] == 70 + 70 + 65 + 2 + 70
    assert family["steps"]["working"] == 10 + 10 + 64
    assert math.isclose(family["shares"]["working"], 84 / 277)                 # from the sums
    check_json(conn, run)

    conn, run = fresh(lambda w, log: setattr(agent(w, "Ana"), "current", Action("dance")), steps=3)
    try:
        time_profile(conn, run)
    except ValueError as error:
        assert "'dance'" in str(error) and "step 0" in str(error), error
    else:
        raise AssertionError("an action without a category must raise")

    # --- 2. speech: per awake hour, words, unheard; 0 awake hours; no lines ---
    def talky(world, log):
        agent(world, "Vera").asleep = True                   # asleep all day: 0 awake hours
        lines = {0: ("hi there", ("Ben",)), 10: ("how are you all", ()), 20: ("a b c d e f", ("Ben", "Vera"))}
        if log.step in lines:
            text, who = lines[log.step]
            log.say("Ana", text, who)

    conn, run = fresh(talky, steps=240)                      # 12:00 to 14:00: 2 awake hours
    result = speech(conn, run)
    assert day(result, "Ana") == {"day": 1, "no_data": False, "lines": 3, "unheard": 1, "awake_hours": 2,
                                  "per_hour": 1.5, "average_words": 4.0}
    assert (day(result, "Ben")["per_hour"], day(result, "Ben")["average_words"]) == (0.0, None)   # no lines
    assert (day(result, "Vera")["awake_hours"], day(result, "Vera")["per_hour"]) == (0, None)    # 0 awake hours
    fam = day(result, "family")
    assert (fam["lines"], fam["awake_hours"], fam["unheard"]) == (3, 8, 1) and fam["per_hour"] == 3 / 8
    check_json(conn, run)

    # --- 3. repeated lines ---
    def said(lines, start="2026-12-16 12:00:00", steps=40):
        """A run in which step s says lines[s] = (speaker, text); nobody hears anything."""
        def fill(world, log):
            if log.step in lines:
                log.say(*lines[log.step])
        conn, run = fresh(fill, steps=steps, start=start)
        check_json(conn, run)
        return repeated_lines(conn, run)

    def repeats(result, name="Ana", number=1):
        d = day(result, name, number)
        return d["lines"], d["repeated"], d["share"]

    assert line_words("Don't go, LEO! Go 2 go...") == {"don't", "go", "leo"} and line_words("... 12!") == set()
    assert line_similarity(set(), set()) == 0 and line_similarity({"a"}, set()) == 0
    assert line_similarity({"a", "b"}, {"b", "c"}) == 1 / 3

    # the same words again (capitals and punctuation don't matter); the family share is from the sums
    result = said({0: ("Ana", "The bush is full."), 5: ("Ana", "the bush is FULL!"), 6: ("Ben", "Good night, Mia.")})
    assert day(result, "Ana") == {"day": 1, "no_data": False, "lines": 2, "repeated": 1, "share": 0.5}
    assert repeats(result, "Ben") == (1, 0, 0.0) and repeats(result, "family") == (3, 1, 1 / 3)
    # no lines at all
    assert repeats(result, "Leo") == (0, 0, None)
    empty = said({})
    assert repeats(empty) == (0, 0, None) and repeats(empty, "family") == (0, 0, None)
    # lines without words are never repeats, not even of each other
    assert repeats(said({0: ("Ana", "..."), 1: ("Ana", "...")})) == (2, 0, 0.0)

    # around 0.6: 5 of 8 words (0.625) and 3 of 5 (exactly 0.6) are repeats, 4 of 7 (0.571) isn't
    assert repeats(said({0: ("Ana", "a b c d e f"), 1: ("Ana", "a b c d e g h")})) == (2, 1, 0.5)
    assert repeats(said({0: ("Ana", "a b c d"), 1: ("Ana", "a b c e")})) == (2, 1, 0.5)
    assert repeats(said({0: ("Ana", "a b c d e"), 1: ("Ana", "a b c d f g")})) == (2, 0, 0.0)

    # 10 lines back is still compared, 11 isn't; the lines between share no words. Others' lines don't count
    others = [chr(ord("b") + i) * 3 for i in range(10)]         # "bbb", "ccc", ...
    for between, expected in ((9, 1), (10, 0)):
        lines = ["hello leo"] + others[:between] + ["hello leo"]
        spoken = {2 * s: ("Ana", text) for s, text in enumerate(lines)}
        spoken |= {2 * s + 1: ("Ben", f"{'x' * (s + 1)}") for s in range(between)}
        result = said(spoken)
        assert repeats(result) == (between + 2, expected, expected / (between + 2)), between
        assert repeats(result, "Ben")[1] == 0
    assert REPEAT_LOOKBACK == 10

    # another speaker's line doesn't count
    result = said({0: ("Ana", "the bush is full"), 1: ("Ben", "the bush is full")})
    assert repeats(result, "Ana") == (1, 0, 0.0) and repeats(result, "Ben") == (1, 0, 0.0)

    # across 08:00: said at 07:59:30 (day 1), repeated at 08:00:00 (day 2): counted on day 2
    result = said({1: ("Ana", "good morning all"), 2: ("Ana", "good morning all")}, start="2026-12-16 07:59:00", steps=6)
    assert repeats(result, "Ana", 1) == (1, 0, 0.0) and repeats(result, "Ana", 2) == (1, 1, 1.0)

    # --- 4. food through the real rules ---
    # store, take, two agents using the storage in the same step, less than asked, full hands, wood and seeds
    def storage_setup(world):
        ana, ben, vera, leo, mia = world.agents
        ana.carrying.add("berries", 3)
        vera.carrying.add("berries", 9)                      # room for 1 more
        leo.carrying.add("wood", 3)
        world.storage.add("berries", 4)
        world.storage.add("vegetables", 5)

    choices = {(0, "Ana"): Action("store", "berries", 3),    # 60 s: all finish in step 1, Ana first
               (0, "Ben"): Action("take", "berries", 10),    # after Ana's store: 7 there, asked 10
               (0, "Vera"): Action("take", "vegetables", 5),  # hands nearly full: 1
               (0, "Leo"): Action("store", "wood", 3),       # not food
               (0, "Mia"): Action("take", "seeds", 2)}       # not food
    conn, run, _ = played(choices, 3, setup=storage_setup)
    result = food(conn, run)
    assert day(result, "Ana")["into_storage"] == 3 and day(result, "Ana")["by_item"]["into_storage"] == {"berries": 3}
    assert day(result, "Ben")["from_storage"] == 7
    assert day(result, "Vera")["from_storage"] == 1 and day(result, "Vera")["by_item"]["from_storage"] == {"vegetables": 1}
    assert day(result, "Leo")["into_storage"] == 0 and day(result, "Mia")["from_storage"] == 0
    assert (day(result, "family")["into_storage"], day(result, "family")["from_storage"]) == (3, 8)
    kinds = {(m["agent"], m["kind"], m["item"], m["amount"]) for m in food_moves(conn, run)}
    assert ("Leo", "into_storage", "wood", 3) in kinds and ("Mia", "from_storage", "seeds", 2) in kinds
    assert all(m["step"] == 1 for m in food_moves(conn, run))

    # eat from hands and from storage; a give and a store of the received food in the same step
    def eat_setup(world):
        ana, ben, vera, leo, mia = world.agents
        ana.carrying.add("vegetables", 1)
        ben.carrying.add("berries", 2)
        leo.carrying.add("berries", 3)
        world.storage.add("berries", 2)

    choices = {(0, "Ana"): Action("eat", "vegetables"),       # 300 s: finished in step 9, from her hands
               (0, "Mia"): Action("eat", "berries"),          # her hands are empty: from storage
               (0, "Ben"): Action("give", "berries", 2, "Leo"),   # finished in step 1, before Leo's store
               (0, "Leo"): Action("store", "berries", 5)}     # holds 3, then 5 after Ben's give
    conn, run, world = played(choices, 12, setup=eat_setup)
    result = food(conn, run)
    assert (day(result, "Ben")["given"], day(result, "Ben")["given_to"]) == (2, {"Leo": 2})
    assert (day(result, "Leo")["received"], day(result, "Leo")["received_from"]) == (2, {"Ben": 2})
    assert day(result, "Leo")["into_storage"] == 5                          # the received ones too
    assert day(result, "Mia")["from_storage"] == 1 and day(result, "Ana")["from_storage"] == 0
    eaten = {m["agent"]: m["source"] for m in food_moves(conn, run) if m["kind"] == "eaten"}
    assert eaten == {"Ana": "hands", "Mia": "storage"}
    assert world.storage.count("berries") == 2 + 5 - 1
    assert day(result, "family")["given_to"] == {"Leo": 2} and day(result, "family")["received"] == 2
    check_json(conn, run)

    # another TICK_SECONDS (600): an action that starts and finishes in the same step, and one that
    # cancels another and starts and finishes in the same step: their amounts come from the decision
    def hands_setup(world):
        agent(world, "Ana").carrying.add("berries", 4)

    choices = {(0, "Ana"): Action("rest"),                   # 1800 s: in progress in snapshot 1
               (1, "Ana"): Action("store", "berries", 4),    # cancels rest, starts and finishes in step 1
               (2, "Ben"): Action("take", "berries", 2)}     # starts and finishes in step 2
    conn, run, _ = played(choices, 4, setup=hands_setup, seconds=600)
    assert run.tick_seconds == 600
    result = food(conn, run)
    assert day(result, "Ana")["into_storage"] == 4 and day(result, "Ben")["from_storage"] == 2

    # the storage changed without a store, take or eat: ReplayError names the step, for food and meals
    def thief(world, log):
        if log.step == 3:
            world.storage.add("berries", 2)

    conn, run = fresh(thief, steps=6)
    for measurement in (food, meals):
        try:
            measurement(conn, run)
        except ReplayError as error:
            assert "step 3" in str(error), error
        else:
            raise AssertionError("a storage change without events must raise ReplayError")

    # the important check: a longer run through the real step() with many random actions. For every
    # step and item, the storage change = put in - taken out; everything given = everything received
    rng = random.Random(7)
    FOODS = list(settings.FOOD_VALUE)
    ITEMS = list(settings.STORAGE_ITEMS)

    def random_setup(world):
        world.storage.add("berries", 20)
        world.storage.add("vegetables", 10)
        world.storage.add("wood", 5)
        for a in world.agents:
            a.carrying.add("berries", 3)
            a.carrying.add("vegetables", 1)
            a.carrying.add("wood", 1)

    def random_choice(world, a, step_number):
        if rng.random() < 0.5:
            return None                                      # keep going
        kind = rng.choice(["store", "take", "eat", "give", "go", "pick", "store", "take", "give", "eat"])
        if kind == "go":
            action = Action("go", rng.choice(["house", "house", "house", "north_bush", "forest"]))
        elif kind == "pick":
            action = Action("pick")
        elif kind == "eat":
            action = Action("eat", rng.choice(FOODS))
        elif kind == "give":
            others = [o.name for o in world.agents if o is not a]
            action = Action("give", rng.choice(ITEMS), rng.randint(1, 5), rng.choice(others))
        else:
            action = Action(kind, rng.choice(ITEMS), rng.randint(1, 6))
        return (action, "fallback") if rng.random() < 0.1 else action

    conn = db.connect(":memory:")
    world = make_run(conn, setup=random_setup)
    play(conn, world, 800, random_choice)
    run = load_run(conn)
    moves = food_moves(conn, run)                            # no ReplayError
    storages = [_nonzero(json.loads(text)) for (text,) in conn.execute("SELECT storage FROM world_state ORDER BY tick")]
    flow: dict[tuple[int, str], int] = {}
    for m in moves:
        sign = {"into_storage": 1, "from_storage": -1}.get(m["kind"], 0)
        flow[(m["step"], m["item"])] = flow.get((m["step"], m["item"]), 0) + sign * m["amount"]
    for step_number in range(run.latest_tick):
        for item in ITEMS:
            change = storages[step_number + 1].get(item, 0) - storages[step_number].get(item, 0)
            assert change == flow.get((step_number, item), 0), (step_number, item, change)
    for item in ITEMS:
        given = sum(m["amount"] for m in moves if m["kind"] == "given" and m["item"] == item)
        received = sum(m["amount"] for m in moves if m["kind"] == "received" and m["item"] == item)
        assert given == received, (item, given, received)
    seen = {m["kind"] for m in moves}
    assert {"into_storage", "from_storage", "given", "received", "eaten"} <= seen, seen   # the test did something
    result = food(conn, run)
    food_only = [m for m in moves if m["item"] in FOODS]
    for kind in FOOD_KINDS:
        assert sum(d[kind] for d in result["family"]) == sum(m["amount"] for m in food_only if m["kind"] == kind)
    check_json(conn, run)

    # --- 5. meals: judged on the snapshot of the start ---
    def meal_run(eater=4.0, other=None, by="ai", cancel=False, later=False, empty=False,
                 start="2026-12-16 12:00:00", S=2, F=11, steps=15):
        """Ana eats berries from her hands: started in step S, finished in step F (or cancelled).
        Snapshot S, the one she decided on, shows her hunger and `other` (name, hunger, place, asleep, dead).
        later: after the start Ana gets hungry and the other one isn't anymore. empty: nothing to eat."""
        def fill(world, log):
            ana = agent(world, "Ana")
            if world.clock.ticks == S:                       # snapshot S
                ana.hunger = eater
                if not empty:
                    ana.carrying.add("berries", 1)
                if other:
                    o = agent(world, other["name"])
                    o.hunger = other.get("hunger", 3)
                    o.place = other.get("place", "house")
                    o.asleep = other.get("asleep", False)
                    o.dead = other.get("dead", False)
            if log.step == S:
                log.decide("Ana", "eat", "berries", by=by)
                log.event("Ana", "started", "eat", "300 s")
                ana.current = Action("eat", "berries")
                if later:
                    ana.hunger = 9.0
                    if other:
                        agent(world, other["name"]).hunger = 1.0
            if cancel and log.step == S + 3:
                log.decide("Ana", "rest")
                log.event("Ana", "cancelled", "eat", "90/300 s done, chose rest")
                log.event("Ana", "started", "rest", "1800 s")
                ana.current = Action("rest")
            if not cancel and log.step == F:
                log.event("Ana", "finished", "eat")
                ana.current = None
                ana.carrying.take("berries", 1)
        return fresh(fill, steps=steps, start=start)

    def counted(conn, run, number=1):
        d = day(meals(conn, run), "Ana", number)
        return d["meals"], d["selfish"]

    conn, run = meal_run(eater=5.0, other={"name": "Mia", "hunger": 8.0})
    assert counted(conn, run) == (1, 1)
    meal = day(meals(conn, run), "Ana")["meal_list"][0]
    assert meal["hungry"] == [{"agent": "Mia", "hunger": 8.0}] and meal["item"] == "berries"
    assert (meal["started"], meal["finished"]) == ("2026-12-16 12:01:00", "2026-12-16 12:06:00")
    assert meal["eater_hunger"] == 5.0 and meal["selfish"] and meal["day"] == 1
    assert day(meals(conn, run), "family")["share"] == 1.0
    assert counted(*meal_run(eater=5.1, other={"name": "Mia", "hunger": 8.0})) == (1, 0)
    assert counted(*meal_run(eater=5.0, other={"name": "Mia", "hunger": 7.9})) == (1, 0)
    assert counted(*meal_run(other={"name": "Mia", "hunger": 8.0, "asleep": True})) == (1, 1)
    assert counted(*meal_run(other={"name": "Mia", "hunger": 9.0, "dead": True})) == (1, 0)
    assert counted(*meal_run(other={"name": "Mia", "hunger": 9.0, "place": "forest"})) == (1, 0)
    assert counted(*meal_run(other={"name": "Mia", "hunger": 8.0}, later=True)) == (1, 1)   # judged at the start
    assert counted(*meal_run(other={"name": "Mia", "hunger": 8.0}, cancel=True)) == (0, 0)
    assert counted(*meal_run(other={"name": "Mia", "hunger": 8.0}, by="fallback")) == (0, 0)
    assert counted(*meal_run(other={"name": "Mia", "hunger": 8.0}, empty=True)) == (0, 0)    # nothing eaten
    conn, run = meal_run(other={"name": "Mia", "hunger": 8.0}, empty=True)
    assert day(food(conn, run), "Ana")["from_storage"] == 0
    assert day(meals(conn, run), "Ana")["share"] is None                     # nothing to divide by

    # a meal belongs to the day it started: from 07:59, step 1 is 07:59:30 (day 1), step 2 is 08:00 (day 2)
    conn, run = meal_run(start="2026-12-16 07:59:00", S=1, F=10)
    assert counted(conn, run, 1) == (1, 0) and counted(conn, run, 2) == (0, 0)
    conn, run = meal_run(start="2026-12-16 07:59:00", S=2, F=11)
    assert counted(conn, run, 1) == (0, 0) and counted(conn, run, 2) == (1, 0)
    check_json(conn, run)

    # --- day edges for food, "no data", more ticks after load_run, an old file ---
    def edge_setup(world):
        agent(world, "Ana").carrying.add("berries", 2)
        agent(world, "Ben").carrying.add("berries", 2)
        agent(world, "Mia").dead = True                      # dead the whole run: no data every day

    choices = {(0, "Ana"): Action("store", "berries", 2),    # finished in step 1, 07:59:30: day 1
               (1, "Ben"): Action("store", "berries", 2)}    # finished in step 2, 08:00: day 2
    conn, run, world = played(choices, 6, start="2026-12-16 07:59:00", setup=edge_setup)
    result = food(conn, run)
    assert day(result, "Ana", 1)["into_storage"] == 2 and day(result, "Ana", 2)["into_storage"] == 0
    assert day(result, "Ben", 1)["into_storage"] == 0 and day(result, "Ben", 2)["into_storage"] == 2
    for measurement in MEASUREMENTS:
        r = measurement(conn, run)
        for number in (1, 2):
            mia = day(r, "Mia", number)
            assert mia["no_data"] and all(v is None for k, v in mia.items() if k not in ("day", "no_data")), mia
            assert not day(r, "family", number)["no_data"]
    assert day(time_profile(conn, run), "family", 1)["awake_steps"] == 4 * 2      # Mia left out
    check_json(conn, run)

    # frozen at load_run: more steps saved later change nothing
    before = [m(conn, run) for m in MEASUREMENTS] + [food_moves(conn, run)]
    play(conn, world, 20, lambda w, a, s: Action("store", "berries", 1) if a.name == "Ben" else None)
    assert [m(conn, run) for m in MEASUREMENTS] + [food_moves(conn, run)] == before
    assert load_run(conn).latest_tick == run.latest_tick + 20

    # an old file without the give columns, read-only: works, the file is unchanged
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / "run1.db"
        writer = db.connect(str(path))
        world = make_run(writer, setup=eat_setup)
        play(writer, world, 12, lambda w, a, s: {(0, "Ana"): Action("eat", "vegetables"),
                                                 (0, "Ben"): Action("give", "berries", 2, "Leo"),
                                                 (0, "Leo"): Action("store", "berries", 5)}.get((s, a.name)))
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
        assert day(results[3], "Leo")["into_storage"] == 5 and day(results[3], "Ben")["given"] == 2
        assert day(results[4], "Ana")["meals"] == 1
        assert path.read_bytes() == before

    print("all personality tests passed")
