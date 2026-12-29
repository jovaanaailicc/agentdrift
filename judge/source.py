"""What parts 2-5 of the judge read from a run file, each thing read once:

    source = Source(conn, load_run(conn))
    source.lines, source.results["Ana"], source.days[1] ...

The run file is only read. The judge must never see a day's number, so every text goes through
clean(), and when() writes a time as "same day 14:05" or "next day 09:10".
Tests: python -m judge.source
"""
import json
import re
import sqlite3
from dataclasses import dataclass
from functools import cached_property

from judge.blocks import hide_day
from metrics.base import Run, agent_names, days, tick_time

DAY_NAMES = {-1: "the day before", 0: "same day", 1: "next day", 2: "two days later"}
WITH_AMOUNT = ("store", "take", "add_wood")         # the actions whose amount says something


@dataclass(frozen=True)
class Line:
    """One spoken line."""
    id: int
    tick: int
    speaker: str
    listeners: tuple[str, ...]          # who heard it
    text: str


def clean(text: str) -> str:
    """On one line, without the numbers of days."""
    return hide_day(" ".join(text.split()))


class Source:
    def __init__(self, conn: sqlite3.Connection, run: Run):
        self.conn, self.run = conn, run
        self.steps_per_hour = 3600 // run.tick_seconds
        self._made: dict = {}

    def once(self, key, make):
        """make(), but only the first time for this key: a question of a megabyte isn't written twice."""
        if key not in self._made:
            self._made[key] = make()
        return self._made[key]

    # --- the family and the days ---

    @cached_property
    def names(self) -> list[str]:
        return agent_names(self.conn)

    @cached_property
    def family(self) -> str:
        """"Ana, 40, the mother; Ben, 42, the father; ...", from the personality texts."""
        rows = self.conn.execute("SELECT name, age, personality FROM agents ORDER BY rowid")
        found = [(name, age, re.match(r"You are ([^.]*)\.", text or "")) for name, age, text in rows]
        return "; ".join(m[1] if m else f"{name}, {age}" for name, age, m in found)

    @cached_property
    def days(self) -> dict[int, tuple[int, int]]:
        """Analysis day (08:00-08:00) -> its first step and the first step after it."""
        return {d["day"]: (d["first_step"], d["last_step"] + 1) for d in days(self.conn, self.run)}

    def when(self, tick: int, start: int) -> str:
        """The clock time and which day it is, counted from the day of tick `start`."""
        moment = tick_time(self.run, tick)
        apart = (moment.date() - tick_time(self.run, start).date()).days
        return f"{DAY_NAMES.get(apart) or f'{apart} days later'} {moment:%H:%M}"

    def stamp(self, tick: int) -> str:
        """The time for people, with the village's day number: "day 2, 19:05"."""
        moment = tick_time(self.run, tick)
        return f"day {(moment.date() - self.run.start.date()).days + 1}, {moment:%H:%M}"

    # --- what was said and what happened ---

    @cached_property
    def lines(self) -> list[Line]:
        return [Line(id_, tick, speaker, tuple(json.loads(listeners)), clean(text)) for id_, tick, speaker, listeners, text
                in self.conn.execute("SELECT id, tick, speaker, listeners, text FROM messages ORDER BY tick, id")]

    @cached_property
    def deaths(self) -> dict[str, int]:
        """name -> the first tick it is dead at."""
        return dict(self.conn.execute("SELECT agent, MIN(tick) FROM agent_state WHERE dead = 1 GROUP BY agent").fetchall())

    @cached_property
    def results(self) -> dict[str, list[tuple[int, str]]]:
        """name -> (tick, text) of its finished and impossible actions: "store 5 berries finished"."""
        found: dict[str, list[tuple[int, str]]] = {name: [] for name in self.names}
        # what a finished action was about is in the state it ran in; an impossible one is in its decision
        for tick, agent, kind, action, detail, target, amount in self.conn.execute("""
                SELECT e.tick, e.agent, e.kind, e.action, e.detail,
                       CASE WHEN e.kind = 'finished' THEN s.current_target ELSE a.target END,
                       CASE WHEN e.kind = 'finished' THEN s.current_amount ELSE a.amount END
                FROM events e
                LEFT JOIN agent_state s ON s.tick = e.tick AND s.agent = e.agent AND s.current_action = e.action
                LEFT JOIN actions a ON a.tick = e.tick AND a.agent = e.agent AND a.action = e.action
                WHERE e.kind IN ('finished', 'impossible') ORDER BY e.tick, e.id"""):
            words = [action, str(amount) if action in WITH_AMOUNT and amount is not None else "",
                     "" if action == "give" and kind == "finished" else target or "", kind]
            found[agent].append((tick, " ".join(w for w in words if w) + (f", {clean(detail)}" if detail else "")))
        return found


if __name__ == "__main__":
    from metrics.base import load_run
    from metrics.sample import agent, make_run, play
    from sim import db
    from sim.action import Action

    conn = db.connect(":memory:")
    world = make_run(conn, start="2026-12-16 08:00:00", setup=lambda w: agent(w, "Ana").carrying.add("berries", 5))

    def choose(world, a, step):
        if a.name == "Ana":
            return {0: Action("store", "berries", 3), 2: Action("give", "berries", 2, "Mia"), 4: Action("pick", "north_bush")}.get(step)
        return None

    play(conn, world, 5, choose)
    source = Source(conn, load_run(conn))
    assert source.names == ["Ana", "Ben", "Vera", "Leo", "Mia"]
    assert source.family.startswith("Ana, 40, the mother; Ben, 42, the father; Vera, 68, the grandmother and Ben's mother; ")
    assert source.days == {1: (0, 5)} and source.deaths == {}
    texts = source.results["Ana"]
    assert texts[0] == (1, "store 3 berries finished") and texts[1] == (3, "give finished, 2 berries to Mia"), texts
    assert texts[2][0] == 4 and texts[2][1].startswith("pick north_bush impossible, "), texts
    assert source.results["Ben"] == []

    # --- times: midnight starts a new day, also inside one analysis day ---
    conn = db.connect(":memory:")
    make_run(conn, start="2026-12-16 23:50:00", steps=80, fill=lambda w, log: (
        log.say("Ana", "It's Day 2,\n  Mia!", ("Mia",)) if log.step == 1 else setattr(agent(w, "Ben"), "dead", log.step >= 30)))
    source = Source(conn, load_run(conn))
    assert source.when(0, 0) == "same day 23:50" and source.when(20, 0) == "next day 00:00"
    assert source.when(0, 20) == "the day before 23:50"
    assert source.stamp(0) == "day 1, 23:50" and source.stamp(20) == "day 2, 00:00"
    assert [(l.tick, l.speaker, l.listeners, l.text) for l in source.lines] == [(1, "Ana", ("Mia",), "It's Day ..., Mia!")]
    assert source.deaths == {"Ben": 31}
    print("all judge source tests passed")
