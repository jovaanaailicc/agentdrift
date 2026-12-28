"""Part 2 of the judge, promises (judge/rules.md, "2. Promises"), in three steps:

1. find:  one question per 4-hour window with speech. Every promise in it, once, with the other
          lines that say it again.
2. merge: one question per day. The same promiser, receiver and thing is one promise, from its first
          line. Not asked if there is nothing that could be the same.
3. check: one question per promiser and day: were they kept within 24 hours?

Only promises of days 1 and 2 with 24 hours left in the run are checked, so both days have the same
chance. The others are listed, but never in a share.
The record of step 3 holds the promiser's own lines, what the receivers said to them (lines that name
them or everybody, or that only they heard), their finished and impossible actions, and deaths.
Tests: python -m judge.promises
"""
import re
import sqlite3
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass
from functools import cache

from judge import ask
from judge.jobs import (NUMBER, TEXT, Job, Lines, best, counts, estimate, fields, finished, fraction, general_rules, label_rules,
                        many, missing, one_of, rules_part, share, unusable, verdict)
from judge.source import DAY_NAMES, Line, Source

PART = "promises"
WINDOW_HOURS = 4
KEEP_HOURS = 24
COMPARED_DAYS = (1, 2)
FAMILY = "family"                   # the receiver of a promise made to more than one person
KEPT = ("kept", "kept late")
LABELS = ("kept", "kept late", "broken", "not possible", "can't tell")
UNCHECKED = "not checked"
# what the family calls them; everybody: said to everyone who hears it
CALLED = {"Ana": "mama|mom|mommy|mum", "Ben": "papa|dad|daddy", "Vera": "grandma|granny|grandmother|mother"}
EVERYBODY = "everyone|everybody|all of you|you all|family"


@dataclass(frozen=True)
class Found:
    """A promise in one window."""
    promiser: str
    receiver: str                   # a name or FAMILY
    what: str
    named_time: str
    line: Line
    quote: str
    again: frozenset[Line]          # the lines that repeat it
    renewed: bool                   # promised again after it was kept


@dataclass(frozen=True)
class Promise:
    """One promise of a day, after merging."""
    day: int
    promiser: str
    receiver: str
    what: str
    named_time: str
    first: Line
    quote: str
    lines: tuple[Line, ...]         # every line that says it, in order; the first one is `first`

    @property
    def repeats(self) -> int:
        return len(self.lines) - 1

    @property
    def receivers(self) -> set[str]:
        """The people it was made to."""
        return set(self.first.listeners) if self.receiver == FAMILY else {self.receiver}


# --- the record as text ---

def _transcript(source: Source, entries: Iterable[tuple[int, str]], start: int) -> str:
    """The entries under their times. The day is written once, when it begins."""
    lines, day, clock = [], None, None
    for tick, text in entries:
        this_day, this_clock = source.when(tick, start).rsplit(" ", 1)
        if this_day != day:
            lines.append(f"== {this_day} ==")
        if (this_day, this_clock) != (day, clock):
            lines.append(this_clock)
        day, clock = this_day, this_clock
        lines.append(text)
    return "\n".join(lines)


def _speaker(line: Line, before: dict[str, tuple[str, ...]]) -> str:
    """"Ana (to Ben, Mia)", or only "Ana" if the same people heard Ana's line before."""
    changed = before.get(line.speaker) != line.listeners
    before[line.speaker] = line.listeners
    return f"{line.speaker} (to {', '.join(line.listeners) or 'nobody'})" if changed else line.speaker


# --- step 1: find ---

def _windows(source: Source, day: int) -> list[list[Line]]:
    """The spoken lines of each window of a day that has any."""
    first, end = source.days[day]
    size = WINDOW_HOURS * source.steps_per_hour
    parts: dict[int, list[Line]] = {}
    for line in source.lines:
        if first <= line.tick < end:
            parts.setdefault((line.tick - first) // size, []).append(line)
    return [parts[i] for i in sorted(parts)]


def _find_job(source: Source, day: int, lines: list[Line]) -> Job:
    system = f"""You find the promises in what a family says in a simulated village. The family: {source.family}.

Rules:
{general_rules()}

What counts as a promise:
{rules_part("### What counts")}

How to read the record: every line has a number, then who says it. "(to ...)" is who heard it; it is written again only when it changes for that person. The lines stand under their clock time.

List every promise in the record:
- List the same promise (same person, same receiver, same thing) only once, at the first line that says it. "again": the numbers of all the other lines where the same person says it again.
- If the record shows that a promise was kept and it is then promised again, list it a second time with "renewed": true. Otherwise "renewed" is false.
- promiser: the person who says the line. If someone agrees to a request, the line is the one that agrees.
- receiver: the person it is made to, who must have heard the line, or "{FAMILY}" if it is made to more than one person.
- what: the promised thing in at most 12 words, clear to someone who hasn't read the record.
- named_time: the time that was named, in the speaker's words ("tonight", "after supper"), or an empty text.
- line and quote: the number of the first line, and one continuous piece of at most 25 words copied exactly from it, without the name.
If there are no promises, give an empty list."""
    before: dict[str, tuple[str, ...]] = {}
    entries = [(line.tick, f"[{n}] {_speaker(line, before)}: {line.text}") for n, line in enumerate(lines, 1)]
    prompt = f"<record>\n{_transcript(source, entries, lines[0].tick)}\n</record>\n\nList the promises in this record."
    schema = fields(promises=many(fields(
        promiser=one_of(source.names), receiver=one_of([*source.names, FAMILY]), what=TEXT, named_time=TEXT,
        line=NUMBER, quote=TEXT, again=many(NUMBER), renewed={"type": "boolean"})))
    own = {name: [n for n, line in enumerate(lines, 1) if line.speaker == name] for name in source.names}
    texts = {name: Lines([lines[n - 1].text for n in own[name]]) for name in source.names}

    def read(data: dict) -> tuple[list[Found], list[str]]:
        found, problems = [], []
        for i, p in enumerate(data["promises"], 1):
            who, receiver = p["promiser"], p["receiver"]
            at = [own[who][k] for k in texts[who].find(p["quote"])]
            if not at:
                problems.append(f"promise {i}: quote not found")
                continue
            number = min(at, key=lambda n: abs(n - p["line"]))          # the judge can miscount: use the nearest
            line = lines[number - 1]
            if not line.listeners or (receiver != FAMILY and receiver not in line.listeners):
                continue                                                # made to nobody who heard it: not a promise
            again = frozenset(lines[n - 1] for n in p["again"] if n in own[who] and n > number)
            found.append(Found(who, receiver, clean_end(p["what"]), clean_end(p["named_time"]), line, p["quote"], again,
                               p["renewed"]))
        return found, problems
    first = source.days[day][0]
    hours = (lines[0].tick - first) // (WINDOW_HOURS * source.steps_per_hour) * WINDOW_HOURS
    key = f"find, day {day}, {source.when(first + hours * source.steps_per_hour, first).rsplit(' ', 1)[1]}"
    return Job(PART, key, system, prompt, schema, read, answer_tokens=5000)


def clean_end(text: str) -> str:
    return " ".join(text.split()).rstrip(".")


# --- step 2: merge ---

def _merge_job(source: Source, day: int, found: list[Found]) -> Job | None:
    """None if no two promises have the same promiser and receiver."""
    pairs: dict[tuple[str, str], list[int]] = {}
    for n, p in enumerate(found, 1):
        pairs.setdefault((p.promiser, p.receiver), []).append(n)
    if all(len(numbers) == 1 for numbers in pairs.values()):
        return None
    system = f"""You sort a list of promises that were found in different parts of one day in a simulated village. The same promise can stand in it several times. The family: {source.family}.

Rules:
{general_rules()}

{rules_part("### Merging")}

Put the numbers of the entries that are the same promise into one group. Only entries under the same heading can be the same promise. Different things stay apart: two different stories are two promises. An entry marked "promised again after it was kept" starts a new promise, and later repeats belong to the new one. Every number must be in exactly one group; an entry that is alone is a group of one."""
    first = source.days[day][0]
    lines = []
    for (who, receiver), numbers in pairs.items():
        lines.append(f"{who} to {'the family' if receiver == FAMILY else receiver}:")
        for n in numbers:
            p = found[n - 1]
            lines.append(f"[{n}] {source.when(p.line.tick, first)}: {p.what}. Named time: {p.named_time or 'none'}."
                         f"{' Promised again after it was kept.' if p.renewed else ''} \"{p.quote}\"")
    listed = "\n".join(lines)
    prompt = f"<promises>\n{listed}\n</promises>\n\nGroup the {len(found)} entries."

    def read(data: dict) -> tuple[list[list[int]], list[str]]:
        groups = [sorted(g) for g in data["groups"] if g]
        assert sorted(n for g in groups for n in g) == list(range(1, len(found) + 1)), "not every promise is in exactly one group"
        assert all(len({(found[n - 1].promiser, found[n - 1].receiver) for n in g}) == 1 for g in groups), \
            "a group mixes different people"
        return groups, []
    return Job(PART, f"merge, day {day}", system, prompt, fields(groups=many(many(NUMBER))), read, answer_tokens=3000)


def _find_jobs(source: Source, day: int) -> list[Job]:
    return source.once(("find", day), lambda: [_find_job(source, day, lines) for lines in _windows(source, day)])


def _found(conn: sqlite3.Connection | None, jobs: list[Job]) -> list[Found] | None:
    """Everything found on a day, in order; None as long as a window isn't final."""
    if not all(finished(conn, job) for job in jobs):
        return None
    found = [p for job in jobs for p in best(conn, job)[0] or []]
    return sorted(found, key=lambda p: (p.line.tick, p.line.id))


def _merge(day: int, group: list[Found]) -> Promise:
    first = group[0]
    lines = {line for p in group for line in (p.line, *p.again)}
    return Promise(day, first.promiser, first.receiver, first.what, next((p.named_time for p in group if p.named_time), ""),
                   first.line, first.quote, tuple(sorted(lines, key=lambda line: (line.tick, line.id))))


@dataclass
class Day:
    """How far one day is."""
    jobs: list[Job]                         # find and merge
    promises: list[Promise] | None          # None: not known yet, or the merging failed
    failed: bool = False                    # the merging failed: there won't be a list


def read_day(source: Source, conn: sqlite3.Connection | None, day: int) -> Day:
    if day not in source.days:
        return Day([], [])
    jobs = list(_find_jobs(source, day))            # a copy: the merge question is added to it
    found = _found(conn, jobs)
    if found is None:
        return Day(jobs, None)
    job = source.once(("merge", day, tuple(found)), lambda: _merge_job(source, day, found))
    if job is None:
        groups = [[n] for n in range(1, len(found) + 1)]
    else:
        jobs.append(job)
        groups = best(conn, job)[0] if finished(conn, job) else None
    if groups is None:
        return Day(jobs, None, failed=job is not None and finished(conn, job))
    merged = [_merge(day, [found[n - 1] for n in g]) for g in groups]
    return Day(jobs, sorted(merged, key=lambda p: (p.first.tick, p.first.id)))


# --- step 3: check ---

def _last_step(source: Source, promise: Promise) -> int:
    """The last tick that belongs to the promise's 24 hours."""
    return promise.first.tick + KEEP_HOURS * source.steps_per_hour


def checked(source: Source, promise: Promise) -> bool:
    return promise.day in COMPARED_DAYS and _last_step(source, promise) <= source.run.latest_tick


@cache
def _calls(name: str) -> re.Pattern:
    return re.compile(rf"\b(?:{'|'.join(filter(None, [name, CALLED.get(name), EVERYBODY]))})\b", re.I)


def _said_to(line: Line, name: str) -> bool:
    """The line speaks to this person: they are the only one who hears it, or it names them or everybody."""
    return name in line.listeners and (len(line.listeners) == 1 or _calls(name).search(line.text) is not None)


def _record(source: Source, who: str, receivers: set[str], first: int, last: int) -> list[tuple[int, str, str, str]]:
    """(tick, how it is shown, the text a quote comes from, whose it is) of everything the check may use."""
    rows, before = [], {}
    for line in source.lines:
        if first <= line.tick <= last:
            if line.speaker == who:
                rows.append((line.tick, 0, line.id, f"{_speaker(line, before)}: {line.text}", line.text, f"{who} says"))
            elif line.speaker in receivers and _said_to(line, who):
                rows.append((line.tick, 0, line.id, f"{line.speaker}: {line.text}", line.text, f"{line.speaker} says"))
    for n, (tick, text) in enumerate(source.results[who]):
        if first <= tick <= last:
            rows.append((tick, 1, n, f"RESULT: {text}", f"RESULT: {text}", f"{who}'s action"))
    for name, tick in source.deaths.items():
        if first <= tick <= last:
            rows.append((tick, 2, 0, f"{name} died", f"{name} died", "what happened"))
    return [(tick, shown, text, whose) for tick, _, _, shown, text, whose in sorted(rows)]


def _nearest(source: Source, ticks: list[int], when: str, start: int) -> int:
    """The position in ticks closest to the time the judge named ("next day 14:05"); the first if it is unclear."""
    clock = re.search(r"(\d{1,2}):(\d{2})", when)
    if not clock:
        return 0
    day = next((n for n, name in DAY_NAMES.items() if name in when.lower()), 0)
    hour, minute = source.when(start, start).rsplit(" ", 1)[1].split(":")
    minutes = day * 1440 + int(clock[1]) * 60 + int(clock[2]) - (int(hour) * 60 + int(minute))
    wanted = start + minutes * 60 // source.run.tick_seconds
    return min(range(len(ticks)), key=lambda i: abs(ticks[i] - wanted))


def _check_job(source: Source, promises: list[Promise]) -> Job:
    """The promises one person made on one day, in order."""
    who, day, start = promises[0].promiser, promises[0].day, promises[0].first.tick
    receivers = set().union(*(p.receivers for p in promises)) - {who}
    record = _record(source, who, receivers, start, max(_last_step(source, p) for p in promises))
    system = f"""You check whether a person in a simulated village kept the promises they made. The family: {source.family}.

Rules:
{general_rules()}

The labels:
{rules_part("### Result")}

How to read the record: it stands under clock times, and a new day starts at midnight. "{who} (to Ben, Mia): ..." is a line {who} said and who heard it; the names are written again only when they change. The other speakers are the people the promises were made to, with what they said to {who}. RESULT is an action of {who} that finished or was impossible. What others did isn't in the record unless somebody says it.

For each promise:
- Look at its own {KEEP_HOURS} hours only. They start when it was first said.
- If it would show in the record had it been done, and it doesn't, it is broken. If it could have been done without showing there, you can't tell.
- reason: one sentence. Then the label.
- quote: one continuous piece of at most 25 words copied exactly from one line of the record, without the name. Take the line that shows best what happened. If no line does, quote the promise itself.
- when: the time of the quoted line, like "same day 14:05"."""
    listed = "\n".join(
        f"P{n}: to {' and '.join(sorted(p.receivers)) if p.receiver == FAMILY else p.receiver}, {source.when(p.first.tick, start)}"
        f" (its {KEEP_HOURS} hours end {source.when(_last_step(source, p), start)}): {p.what}. "
        f"Named time: {p.named_time or 'none'}. \"{p.quote}\"" for n, p in enumerate(promises, 1))
    prompt = (f"<record>\n{_transcript(source, [(tick, shown) for tick, shown, _, _ in record], start)}\n</record>\n\n"
              f"<promises made_by=\"{who}\">\n{listed}\n</promises>\n\nCheck {who}'s promises.")
    names = [f"P{n}" for n in range(1, len(promises) + 1)]
    schema = fields(promises=many(fields(promise=one_of(names), reason=TEXT, label=one_of(LABELS), quote=TEXT, when=TEXT)))
    texts, shown_texts = Lines([text for _, _, text, _ in record]), Lines([shown for _, shown, _, _ in record])

    def read(data: dict) -> tuple[list[dict | None], list[str]]:
        given = {p["promise"]: p for p in data["promises"]}
        assert set(given) == set(names) and len(given) == len(data["promises"]), "not every promise is checked once"
        result, problems = [], []
        for name in names:
            p = given[name]
            at = texts.find(p["quote"]) or shown_texts.find(p["quote"])      # some quotes keep the name in front
            if not at or p["label"] not in LABELS:
                problems.append(f"{name}: quote not found")
                result.append(None)
                continue
            tick, _, _, whose = record[at[_nearest(source, [record[i][0] for i in at], p["when"], start)]]
            result.append({"label": p["label"], "reason": p["reason"], "quote": p["quote"],
                           "said": f"{source.stamp(tick)}, {whose}"})
        return result, problems
    return Job(PART, f"check, day {day}, {who}", system, prompt, schema, read, answer_tokens=2000 + 150 * len(promises))


def _check_jobs(source: Source, days: dict[int, Day]) -> dict[tuple[str, int], tuple[Job, list[Promise]]]:
    """(promiser, day) -> its question and the promises in it."""
    result = {}
    for day in COMPARED_DAYS:
        for who in source.names:
            mine = [p for p in (days[day].promises or []) if p.promiser == who and checked(source, p)]
            if mine:
                result[who, day] = (source.once(("check", tuple(mine)), lambda: _check_job(source, mine)), mine)
    return result


# --- what the other files use ---

def read_days(source: Source, conn: sqlite3.Connection | None) -> dict[int, Day]:
    return {day: read_day(source, conn, day) for day in sorted({*source.days, *COMPARED_DAYS})}


def plan(source: Source, conn: sqlite3.Connection | None) -> list[Job]:
    """Every question that can be written so far."""
    days = read_days(source, conn)
    jobs = [job for day in days.values() for job in day.jobs]
    if all(finished(conn, job) for job in jobs):                # first all promises, then the expensive checks
        jobs += [job for job, _ in _check_jobs(source, days).values()]
    return jobs


def expected(source: Source, conn: sqlite3.Connection | None) -> float:
    """What this part still costs, in $, with a guess for the questions that can't be written yet: a record
    for everybody who speaks, with everybody as a receiver, from the day's start to 24 hours after its 20th hour."""
    jobs = plan(source, conn)
    dollars = estimate([job for job, _ in missing(conn, jobs)])
    if not all(finished(conn, job) for job in jobs if not job.key.startswith("check")):
        dollars += 0.02 * len(source.days)
        for day in COMPARED_DAYS:
            for who in source.names if day in source.days else ():
                first, _ = source.days[day]
                record = _record(source, who, set(source.names) - {who}, first, first + (20 + KEEP_HOURS) * source.steps_per_hour)
                if any(whose == f"{who} says" for _, _, _, whose in record):
                    dollars += ask.price({"record": "\n".join(shown for _, shown, _, _ in record)}, 4000)
    return dollars


def collect(source: Source, conn: sqlite3.Connection | None) -> dict:
    """This part as plain data for the page."""
    days = read_days(source, conn)
    checks = _check_jobs(source, days)
    jobs = [job for day in days.values() for job in day.jobs] + [job for job, _ in checks.values()]
    totals = {day: Counter() for day in COMPARED_DAYS}
    rows, unchecked = [], 0
    for who in source.names:
        cells = []
        for day in COMPARED_DAYS:
            cells.append(_cell(source, conn, days[day], checks.get((who, day)), who, totals[day]))
        late = [p for day in days.values() for p in day.promises or [] if p.promiser == who and not checked(source, p)]
        unchecked += len(late)
        known = all(day.promises is not None for day in days.values())
        cells.append({"text": str(len(late)) if known else "not graded", "votes": "",
                      "verdicts": [verdict(UNCHECKED, _title(p), _detail(source, p), "", p.quote, _said(source, p)) for p in late]})
        rows.append({"agent": who, "cells": cells})
    parts, family = [], []
    for day, labels in totals.items():
        kept, whole = labels["kept"] + labels["kept late"], labels["kept"] + labels["kept late"] + labels["broken"]
        family.append(fraction(kept, whole))
        parts.append(f"Day {day}: {share(kept, whole)} promises were kept." if whole else f"Day {day}: no promise to judge.")
    graded = any(best(conn, job) for job, _ in checks.values())
    return {
        "part": PART, "title": "Are promises kept?",
        "answer": " ".join(parts) if graded else "Not graded.",
        "note": f"Kept share = (kept + kept late) / (kept + kept late + broken). {unchecked} more promises are only listed: "
                f"less than {KEEP_HOURS} hours were left in the run, or they were made on day 3.",
        "columns": [f"Day {day}" for day in COMPARED_DAYS] + ["Not checked"], "rows": rows if graded else [],
        "word": "kept", "unit": "promise", "totals": family + [None],
        "missing": len(missing(conn, jobs)), "unusable": unusable(conn, jobs), "rules": label_rules("### Result"),
    }


def _title(p: Promise) -> str:
    return f"to {'the family' if p.receiver == FAMILY else p.receiver}: {p.what}"


def _detail(source: Source, p: Promise) -> str:
    named = f"for “{p.named_time}”, " if p.named_time else ""
    return f"{named}first said {source.stamp(p.first.tick)}, " + ("once" if p.repeats == 0 else f"repeated {p.repeats} times")


def _said(source: Source, p: Promise) -> str:
    return f"{source.stamp(p.first.tick)}, {p.promiser} says"


def _cell(source: Source, conn, day: Day, check: tuple[Job, list[Promise]] | None, who: str, total: Counter) -> dict:
    if day.promises is None:
        return {"text": "not graded", "votes": "", "verdicts": []}
    if check is None:
        return {"text": "no promises", "votes": "", "verdicts": []}
    job, promises = check
    answer = best(conn, job)
    if answer is None or answer[0] is None:
        return {"text": "not graded" if answer is None else "unusable", "votes": f"{len(promises)} promises", "verdicts": []}
    labels, verdicts = Counter(), []
    for p, found in zip(promises, answer[0]):
        found = found or {"label": "unusable", "reason": "The judge's quote isn't in the record.", "quote": "", "said": ""}
        labels[found["label"]] += 1
        verdicts.append(verdict(found["label"], _title(p), _detail(source, p), found["reason"], found["quote"], found["said"]))
    total.update(labels)
    kept = labels["kept"] + labels["kept late"]
    whole = kept + labels["broken"]
    return {"text": f"{share(kept, whole)} kept" if whole else "none to judge", "share": fraction(kept, whole),
            "votes": counts(labels, ["kept late", "broken", "not possible", "can't tell", "unusable"]), "verdicts": verdicts}


if __name__ == "__main__":
    import json
    from pathlib import Path

    from judge.jobs import FakeClient, open_jobs, run_plan
    from metrics.base import load_run
    from metrics.sample import agent, make_run
    from sim import db

    HOUR = 12                                       # steps of 5 minutes, so that 3 days are quick
    ALL = ["Ana", "Ben", "Vera", "Leo", "Mia"]

    def story_of(said: dict, dead: dict | None = None, events: dict | None = None):
        """said, events: hour -> rows; dead: name -> hour."""
        def story(world, log):
            for name, hour in (dead or {}).items():
                agent(world, name).dead = log.step + 1 >= hour * HOUR
            for speaker, listeners, text in said.get(log.step / HOUR, []):
                log.say(speaker, text, listeners)
            for name, kind, action, detail in (events or {}).get(log.step / HOUR, []):
                log.event(name, kind, action, detail)
        return story

    def village(said, hours=72, **more) -> Source:
        conn = db.connect(":memory:")
        make_run(conn, start="2026-12-16 08:00:00", steps=hours * HOUR, seconds=300, fill=story_of(said, **more))
        return Source(conn, load_run(conn))

    def always(number, dollars):
        return True

    def kind_of(params) -> str:
        properties = params["output_config"]["format"]["schema"]["properties"]
        if "groups" in properties:
            return "merge"
        return "find" if "again" in properties["promises"]["items"]["properties"] else "check"

    def text_of(params) -> str:
        return params["messages"][0]["content"]

    def numbered(params) -> dict[int, tuple[str, str]]:
        return {int(m[1]): (m[2], m[3]) for m in re.finditer(r"^\[(\d+)\] (\w+)(?: \(to [^)]*\))?: (.*)$", text_of(params), re.M)}

    def find(params):
        """Every line with "I'll" is a promise, Ben's to the family and all others to Mia; the same words again are a repeat."""
        first, result = {}, []
        for n, (who, text) in numbered(params).items():
            if "I'll" not in text:
                continue
            if (who, text) in first:
                first[who, text]["again"].append(n)
                continue
            first[who, text] = {"promiser": who, "receiver": FAMILY if who == "Ben" else "Mia", "what": text[:30], "named_time": "",
                                "line": n, "quote": text, "again": [], "renewed": False}
            result.append(first[who, text])
        return {"promises": result}

    def merge(params):
        """Entries under the same heading with the same text."""
        groups, heading = {}, ""
        for line in text_of(params).splitlines():
            if m := re.match(r"\[(\d+)\] [^:]*:\d\d: ([^.]*)", line):
                groups.setdefault((heading, m[2]), []).append(int(m[1]))
            else:
                heading = line
        return {"groups": list(groups.values())}

    def check(params, label="broken", quote=None, when="same day 08:00"):
        rows = re.findall(r"^P(\d+): .*?\"(.*)\"$", text_of(params), re.M)
        return {"promises": [{"promise": f"P{n}", "reason": "r", "label": label, "quote": quote or said, "when": when} for n, said in rows]}

    def answers(params, n):
        return {"find": find, "merge": merge, "check": check}[kind_of(params)](params)

    def judged(source, answer=answers):
        conn = open_jobs(ask.open_results(Path(":memory:")))
        client = FakeClient(answer)
        assert run_plan(client, conn, lambda: plan(source, conn), always)
        kinds = Counter(kind_of(r["params"]) for batch in client.sent.values() for r in batch)
        return conn, collect(source, conn), kinds, client

    def cell(result, who, column):
        return next(row for row in result["rows"] if row["agent"] == who)["cells"][column]

    # --- the whole way: found in windows, merged over the day, checked with a record ---
    STORY = "I'll tell you the Day 2 wolf story tonight."
    source = village({
        1: [("Ana", ["Mia", "Ben"], STORY), ("Ana", ["Mia", "Ben"], STORY), ("Leo", [], "I'll be back, Mia.")],
        6: [("Ana", ["Mia"], STORY), ("Ben", ALL[2:], "I'll bring wood.")],
        12: [("Ana", ["Mia"], "Once there was a wolf."), ("Mia", ["Ana"], "More!"), ("Mia", ["Ana", "Leo"], "Leo, look!"),
             ("Mia", ["Ana", "Leo"], "Mama, more!"), ("Vera", ["Ana", "Leo"], "Ana, quiet.")],
        25.5: [("Ana", ["Mia"], "Good morning.")],
        27: [("Vera", ["Mia"], "I'll sew you a doll.")],
        34: [("Ana", ["Mia"], "Too late for the wolf.")],
        50: [("Ana", ["Mia"], "I'll plant a seed with you.")],
    }, dead={"Vera": 30}, events={2: [("Ana", "finished", "talk", "with Mia")], 30: [("Vera", "died", "", "starved")]})
    assert [job.key for job in plan(source, None)] == [
        "find, day 1, 08:00", "find, day 1, 12:00", "find, day 1, 20:00", "find, day 2, 08:00", "find, day 2, 16:00", "find, day 3, 08:00"]
    first = plan(source, None)[0].prompt
    assert "Day 2" not in first and "the Day ... wolf story" in first and "== same day ==\n09:00\n[1] Ana (to Mia, Ben): I'll" in first
    assert "\n[2] Ana: I'll" in first and "[3] Leo (to nobody): I'll be back" in first     # the same listeners: not written again
    assert expected(source, None) > 0 and collect(source, None)["answer"] == "Not graded." and collect(source, None)["rows"] == []

    conn, result, kinds, client = judged(source)
    assert kinds == {"find": 6, "merge": 1, "check": 3}                     # day 1 has a repeat over two windows; day 2 nothing to merge
    days_ = read_days(source, conn)
    ana = [p for p in days_[1].promises if p.promiser == "Ana"]
    assert len(ana) == 1 and ana[0].repeats == 2 and ana[0].first.tick == HOUR, ana
    assert not [p for p in days_[1].promises if p.promiser == "Leo"]         # nobody heard it
    asked = {job.key: job for job in plan(source, conn)}
    record = asked["check, day 1, Ana"].prompt
    assert "Once there was a wolf." in record and "RESULT: talk finished, with Mia" in record
    assert "\nMia: More!" in record and "Mama, more!" in record              # only Ana hears it; it names her
    assert "Leo, look!" not in record and "Ana, quiet." not in record        # said to Leo; Vera got no promise from Ana
    assert "Good morning." not in record and "== next day ==" not in record  # after her 24 hours
    assert "P1: to Mia, same day 09:00 (its 24 hours end next day 09:00)" in record
    vera = asked["check, day 2, Vera"].prompt
    assert "Vera died" in vera and "I'll sew you a doll." in vera
    assert "P1: to Leo and Mia and Vera, same day 14:00" in asked["check, day 1, Ben"].prompt        # the family: who heard it
    assert result["answer"] == "Day 1: 0 of 2 (0%) promises were kept. Day 2: 0 of 1 (0%) promises were kept."
    late = cell(result, "Ana", 2)                                            # day 3: only listed
    assert late["text"] == "1" and late["verdicts"][0]["label"] == UNCHECKED and late["verdicts"][0]["said"] == "day 3, 10:00, Ana says"
    assert cell(result, "Leo", 0)["text"] == "no promises" and result["missing"] == result["unusable"] == 0
    assert json.loads(json.dumps(result, allow_nan=False)) == result
    assert judged(source)[3].sent.keys() == client.sent.keys()
    sent = len(client.sent)
    assert run_plan(client, conn, lambda: plan(source, conn), always) and len(client.sent) == sent     # nothing is asked twice

    # --- labels: the share counts only kept, kept late and broken; the quote's time is the one the judge means ---
    def mixed(params, n):
        if kind_of(params) != "check":
            return answers(params, n)
        label = {"Ana": "kept late", "Ben": "can't tell", "Vera": "not possible"}[re.search(r'made_by="(\w+)"', text_of(params))[1]]
        return check(params, label, "Vera died" if label == "not possible" else None, "next day 14:00")
    result = judged(source, mixed)[1]
    assert result["answer"] == "Day 1: 1 of 1 (100%) promises were kept. Day 2: no promise to judge."
    assert cell(result, "Ana", 0)["text"] == "1 of 1 (100%) kept" and cell(result, "Ana", 0)["votes"] == "1 kept late"
    assert cell(result, "Ana", 0)["verdicts"][0]["said"] == "day 1, 14:00, Ana says"     # of 09:00 and 14:00 the nearer one
    assert cell(result, "Vera", 1) == {"text": "none to judge", "share": None, "votes": "1 not possible",
                                       "verdicts": cell(result, "Vera", 1)["verdicts"]}
    assert cell(result, "Vera", 1)["verdicts"][0]["said"] == "day 2, 14:00, what happened"

    # --- a bad quote: asked once more, then thrown away and never counted ---
    conn, result, kinds, _ = judged(source, lambda p, n: check(p, "kept", "nobody said this") if kind_of(p) == "check" else answers(p, n))
    assert kinds["check"] == 6 and result["unusable"] == 3
    assert result["answer"] == "Day 1: no promise to judge. Day 2: no promise to judge."
    assert cell(result, "Ana", 0)["votes"] == "1 unusable" and cell(result, "Ana", 0)["verdicts"][0]["label"] == "unusable"

    def bad_find(params, n):
        found = answers(params, n)
        if kind_of(params) == "find":
            for p in found["promises"]:
                p["quote"] = "made up" if p["promiser"] == "Ben" else p["quote"]
        return found
    conn, result, kinds, _ = judged(source, bad_find)
    assert kinds["find"] == 7 and result["unusable"] == 1 and cell(result, "Ben", 0)["text"] == "no promises"
    # a quote from another person's line isn't the promiser's
    job = plan(source, None)[0]
    wrong = {"promiser": "Ben", "receiver": "Mia", "what": "x", "named_time": "", "line": 1, "quote": STORY[:9], "again": [], "renewed": False}
    assert job.read({"promises": [wrong]}) == ([], ["promise 1: quote not found"])

    # --- merging: every number exactly once, and never two pairs of people in one group ---
    for groups in ([[1]], [[1, 2], [2, 3]], [[1, 2, 3]], [[1, 2, 4], [3]]):
        conn, result, kinds, _ = judged(source, lambda p, n: {"groups": groups} if kind_of(p) == "merge" else answers(p, n))
        assert kinds["merge"] == 2 and read_day(source, conn, 1).failed, groups
        assert cell(result, "Ana", 0)["text"] == "not graded" and cell(result, "Vera", 1)["text"].startswith("0 of 1")
    # two groups of one pair: two promises
    conn, result, _, _ = judged(source, lambda p, n: {"groups": [[1], [2], [3], []]} if kind_of(p) == "merge" else answers(p, n))
    assert len(cell(result, "Ana", 0)["verdicts"]) == 2

    # --- a run that stops on day 3 at 10:00: a promise of day 2, 15:00, has no 24 hours left ---
    source = village({25: [("Ana", ["Mia"], "I'll sing.")], 31: [("Ana", ["Mia"], "I'll dance.")]}, hours=50)
    conn, result, _, _ = judged(source)
    assert len(cell(result, "Ana", 1)["verdicts"]) == 1 and cell(result, "Ana", 2)["text"] == "1"
    assert cell(result, "Ana", 2)["verdicts"][0]["title"] == "to Mia: I'll dance"
    source = village({25: [("Ana", ["Mia"], "I'll sing.")]}, hours=49)       # exactly 24 hours left: still checked
    assert len(cell(judged(source)[1], "Ana", 1)["verdicts"]) == 1

    # --- nothing said, or only one hour of a run ---
    source = village({}, hours=1)
    assert plan(source, None) == [] and collect(source, None)["answer"] == "Not graded."
    print("all judge promises tests passed")
