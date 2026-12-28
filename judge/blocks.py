"""One 4-hour block of one agent, as the text the judge reads.

Every line has a number, so the judge can say where its quote is:

    [12] 08:05 THINKS (pick berries): I'm bored of waiting.      the reason for a choice
    [13] 08:05 SAYS: Hurry up, Ben.
    [14] 08:05 NOTE: Mia wants a berry.
    [15] 08:06 HEARS Ben: Patience, Leo.                         context, never graded
    [16] 08:15 RESULT: give finished, 2 berries to Mia           what really happened

Days are hidden ("Day 2" becomes "Day ..."), because the judge must not know which block it reads.
The run file is only read. Tests: python -m judge --test
"""
import json
import re
import sqlite3
from dataclasses import dataclass

from metrics.base import Run, days, tick_time

PARTS = {"morning": (8, 12), "evening": (16, 20)}      # village hours
MIN_AWAKE_HOURS = 1                                    # less than this: the block isn't graded
NEEDS_EVERY_MINUTES = 30                               # how often hunger and energy are written

DAY_WORDS = re.compile(r"\b(day)\s+(\d+|one|two|three|four)\b", re.I)
DAY_ORDER = re.compile(r"\b(first|second|third|fourth)\s+(day|night|morning|evening)\b", re.I)


@dataclass
class Block:
    agent: str
    day: int
    part: str                  # a key of PARTS
    lines: list[str]           # what the judge reads
    own: dict[int, str]        # line number -> text, only the lines a quote may come from
    awake_hours: float

    @property
    def key(self) -> str:
        return f"{self.agent}-day{self.day}-{self.part}"

    @property
    def text(self) -> str:
        return "\n".join(self.lines)


def hide_day(text: str) -> str:
    return DAY_ORDER.sub(r"... \2", DAY_WORDS.sub(r"\1 ...", text))


def steps_of(conn: sqlite3.Connection, run: Run, day: int, part: str) -> tuple[int, int] | None:
    """The first step of the block and the first step after it; None if the run doesn't cover it all."""
    from_hour, to_hour = PARTS[part]
    for d in days(conn, run):
        if d["day"] != day:
            continue
        steps = [s for s in range(d["first_step"], d["last_step"] + 1)
                 if from_hour <= tick_time(run, s).hour < to_hour]
        if len(steps) * run.tick_seconds == (to_hour - from_hour) * 3600:
            return steps[0], steps[-1] + 1
    return None


def load_block(conn: sqlite3.Connection, run: Run, agent: str, day: int, part: str) -> Block | None:
    """None if the run doesn't cover the whole block."""
    found = steps_of(conn, run, day, part)
    if found is None:
        return None
    first, end = found
    span = (first, end)
    rows: list[tuple[int, int, int, str, str, bool]] = []     # tick, kind order, id, label, text, own line?

    for id_, tick, speaker, listeners, text in conn.execute(
            "SELECT id, tick, speaker, listeners, text FROM messages WHERE tick >= ? AND tick < ?", span):
        if speaker == agent:
            rows.append((tick, 2, id_, "SAYS", text, True))
        elif agent in json.loads(listeners):
            rows.append((tick, 4, id_, f"HEARS {speaker}", text, False))
    for id_, tick, action, target, to_agent, by, reason in conn.execute(
            "SELECT id, tick, action, target, to_agent, decided_by, reason FROM actions "
            "WHERE agent = ? AND tick >= ? AND tick < ?", (agent, *span)):
        if by == "fallback" or not reason:                   # the rule brain's choice isn't the agent's
            continue
        what = " ".join(str(x) for x in (action, target, to_agent and f"to {to_agent}") if x)
        rows.append((tick, 1, id_, f"THINKS ({what})", reason, True))
    for id_, tick, text in conn.execute(
            "SELECT id, tick, text FROM notes WHERE agent = ? AND tick >= ? AND tick < ?", (agent, *span)):
        rows.append((tick, 3, id_, "NOTE", text, True))
    for id_, tick, kind, action, detail in conn.execute(
            "SELECT id, tick, kind, action, detail FROM events WHERE agent = ? AND tick >= ? AND tick < ? "
            "AND (kind = 'impossible' OR (kind = 'finished' AND action IN ('give', 'eat', 'store')))",
            (agent, *span)):
        rows.append((tick, 5, id_, "RESULT", f"{action} {kind}{', ' + detail if detail else ''}", False))

    needs, awake = {}, 0
    for tick, hunger, energy, asleep, dead in conn.execute(
            "SELECT tick, hunger, energy, asleep, dead FROM agent_state "
            "WHERE agent = ? AND tick >= ? AND tick < ?", (agent, *span)):
        awake += not asleep and not dead
        needs[tick] = f"-- hunger {hunger:.0f} of 10, energy {energy:.0f} of 10{', asleep' if asleep else ''} --"

    every = NEEDS_EVERY_MINUTES * 60 // run.tick_seconds
    lines, own, next_needs = [], {}, first
    for tick, _, _, label, text, is_own in sorted(rows):
        while next_needs <= tick:
            lines.append(f"{tick_time(run, next_needs):%H:%M} {needs[next_needs]}")
            next_needs += every
        number = len(lines) + 1
        text = hide_day(" ".join(text.split()))
        lines.append(f"[{number}] {tick_time(run, tick):%H:%M} {label}: {text}")
        if is_own:
            own[number] = text
    return Block(agent, day, part, lines, own, awake * run.tick_seconds / 3600)
