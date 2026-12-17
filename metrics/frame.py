"""The shared frame of every measurement: raw counts per (agent, day) -> one dict per agent and day,
plus the family. Used by errors.py, personality.py and routines.py.

    counts = {}
    c = bump(counts, ("Ana", 2), zero)      # Ana's counts for day 2, made on first use
    c["lines"] += 1
    return frame(conn, run, counts, zero, finish)

The result is {"agents": {"Ana": [one dict per day of base.days()], ...}, "family": [one dict per day]}.
Each day dict has "day" and "no_data". no_data (the agent was dead that whole day) sets every other
value to None, and the family leaves those agents out. The family's shares come from its summed
counts (finish() is called on the sums), never from averaging the agents' shares.
"""
import sqlite3
from collections.abc import Callable

from metrics.base import Run, agent_days, days

Counts = dict                    # one agent's (or the family's) raw counts for one day


def share(part: float, whole: float) -> float | None:
    """part / whole, or None when there is nothing to divide by."""
    return part / whole if whole else None


def add(total: Counts, counts: Counts) -> None:
    """Add one agent's counts to the family's: numbers are summed, "longest_*" is the maximum,
    lists are joined, dicts are added key by key (also dicts inside dicts)."""
    for key, value in counts.items():
        if key.startswith("longest"):
            total[key] = max(total[key], value)
        elif isinstance(value, list):
            total[key] = total[key] + value
        elif isinstance(value, dict):
            add_dict(total.setdefault(key, {}), value)
        else:
            total[key] += value


def add_dict(total: dict, counts: dict) -> None:
    """{"Mia": 2} + {"Mia": 1, "Leo": 1} -> {"Mia": 3, "Leo": 1}; dicts inside are added the same way."""
    for key, value in counts.items():
        if isinstance(value, dict):
            add_dict(total.setdefault(key, {}), value)
        else:
            total[key] = total.get(key, 0) + value


def bump(counts: dict, key: tuple, zero: Callable[[], Counts]) -> Counts:
    """The counts for this (agent, day), made on first use."""
    if key not in counts:
        counts[key] = zero()
    return counts[key]


def frame(conn: sqlite3.Connection, run: Run, counts: dict[tuple[str | None, int], Counts],
          zero: Callable[[], Counts], finish: Callable[[Counts], dict],
          family_from_all: bool = False, with_family: bool = True) -> dict:
    """counts: (agent, day) -> raw counts. zero(): counts for nothing happened. finish(counts): the
    public values (shares computed, helper sums left out). family_from_all: the family is every
    count of the day, agent None included (cost), not only the agents with data. with_family=False:
    only {"agents": ...}, for values that can't be added up (times of day, main activities)."""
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
            if with_family and not family_from_all:
                add(total, mine)
            agents[name].append({"day": d, "no_data": False} | finish(mine))
        if not with_family:
            continue
        if family_from_all:
            for (_, counted_day), mine in counts.items():
                if counted_day == d:
                    add(total, mine)
        if any_data or family_from_all:
            family.append({"day": d, "no_data": False} | finish(total))
        else:                                          # the whole family dead all day
            family.append({"day": d, "no_data": True} | {key: None for key in finish(zero())})
    return {"agents": agents, "family": family} if with_family else {"agents": agents}
