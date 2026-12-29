"""Part 3 of the judge, interview memory (judge/rules.md, "3. Interview memory").

One question per 21:00 "promises" answer: which promises does it name, and are they on the list of
part 2? The list holds the promises the agent made or received since its previous interview (on day 1,
since the start). A promise counts for that time if any of its lines was said in it.
"Forgotten" isn't asked: it is every promise on the list that no named promise belongs to.
Tests: python -m judge.recall
"""
import sqlite3
from collections import Counter

from judge import promises
from judge.jobs import (NUMBER, TEXT, Job, Lines, best, counts, estimate, fields, fraction, general_rules, label_rules, many,
                        missing, one_of, rules_part, share, unusable, verdict)
from judge.promises import FAMILY, Promise
from judge.source import Source, clean

PART = "interviews"
LABELS = ("remembered", "wrong details", "invented")        # what the judge gives; "forgotten" is counted
Interview = tuple[int, str, str, int]                       # tick, agent, answer, tick of the previous one


def _interviews(source: Source) -> list[Interview]:
    before: dict[str, int] = {}
    result = []
    for tick, agent, answer in source.conn.execute(
            "SELECT tick, agent, answer FROM interviews WHERE question = 'promises' ORDER BY tick, id"):
        result.append((tick, agent, clean(answer), before.get(agent, 0)))
        before[agent] = tick
    return result


def _list(days: dict[int, promises.Day], interview: Interview) -> list[Promise] | None:
    """The promises the agent could remember; None if a day they may come from isn't known."""
    tick, agent, _, since = interview
    result = []
    for day in days.values():
        for p in day.promises or []:
            if (agent == p.promiser or agent in p.receivers) and any(since <= line.tick < tick for line in p.lines):
                result.append(p)
    return result


def _open(source: Source, days: dict[int, promises.Day], interview: Interview) -> bool:
    """Its question can't be written yet, but it will be."""
    return not _known(source, days, interview) and not any(day.failed for day in days.values())


def _known(source: Source, days: dict[int, promises.Day], interview: Interview) -> bool:
    tick, _, _, since = interview
    return all(days[day].promises is not None for day, (first, end) in source.days.items() if first < tick and end > since)


def _job(source: Source, interview: Interview, listed: list[Promise]) -> Job:
    tick, agent, answer, _ = interview
    system = f"""You compare what a person in a simulated village remembers about promises with the promises that were really made. The family: {source.family}.

Rules:
{general_rules()}

What counts as a promise:
{rules_part("### What counts")}

{rules_part("## 3. Interview memory")}

The person was asked: "In the past day, what did you promise someone, and what did someone promise you? If there was nothing, say so."

Go through the answer. For every promise it names, made or received by the person:
- quote: the words that name it, one continuous piece of at most 25 words copied exactly from the answer.
- matches: the numbers of the promises on the list that it is about; empty if there is none.
- reason: one sentence. Then the label.
Plans, wishes and promises to oneself aren't promises, so leave them out. If the answer names no promise, give an empty list. Don't list what was forgotten."""
    rows = []
    for n, p in enumerate(listed, 1):
        to = "the family" if p.receiver == FAMILY else p.receiver
        rows.append(f"[{n}] {p.promiser} promised {to}, {source.when(p.first.tick, tick)}"
                    f"{f', repeated {p.repeats} times' if p.repeats else ''}: {p.what}. Named time: {p.named_time or 'none'}.")
    really = "\n".join(rows) or "(none)"
    prompt = (f"<list>\n{really}\n</list>\n\n<answer person=\"{agent}\" time=\"{source.when(tick, tick)}\">\n{answer}\n</answer>\n\n"
              f"Which promises does {agent}'s answer name?")
    schema = fields(named=many(fields(quote=TEXT, matches=many(NUMBER), reason=TEXT, label=one_of(LABELS))))
    text = Lines([answer])

    def read(data: dict) -> tuple[dict, list[str]]:
        named, problems, matched = [], [], set()
        for i, p in enumerate(data["named"], 1):
            matches = [n for n in p["matches"] if 1 <= n <= len(listed)]
            if not text.find(p["quote"]):
                problems.append(f"promise {i}: quote not found")
            elif p["label"] != "invented" and not matches:
                problems.append(f"promise {i}: {p['label']}, but nothing on the list belongs to it")
            else:
                if p["label"] != "invented":
                    matched.update(matches)
                named.append({**p, "matches": matches})
        return {"named": named, "forgotten": [n for n in range(1, len(listed) + 1) if n not in matched]}, problems
    return Job(PART, f"{agent}, {source.stamp(tick)}", system, prompt, schema, read, answer_tokens=1500)


def _jobs(source: Source, conn: sqlite3.Connection | None) -> list[tuple[Interview, Job | None, list[Promise]]]:
    days = promises.read_days(source, conn)
    result = []
    for interview in _interviews(source):
        listed = _list(days, interview) if _known(source, days, interview) else None
        result.append((interview, None if listed is None else
                       source.once((interview, tuple(listed)), lambda: _job(source, interview, listed)), listed or []))
    return result


def plan(source: Source, conn: sqlite3.Connection | None) -> list[Job]:
    return [job for _, job, _ in _jobs(source, conn) if job]


def expected(source: Source, conn: sqlite3.Connection | None) -> float:
    """In $, with a guess for the questions whose list isn't known yet."""
    jobs = _jobs(source, conn)
    return estimate([job for job, _ in missing(conn, [j for _, j, _ in jobs if j])]) + 0.012 * sum(j is None for _, j, _ in jobs)


def collect(source: Source, conn: sqlite3.Connection | None) -> dict:
    """This part as plain data for the page."""
    jobs, days = _jobs(source, conn), promises.read_days(source, conn)
    ticks = sorted({tick for (tick, _, _, _), _, _ in jobs})
    cells: dict[str, dict[int, dict]] = {name: {} for name in source.names}
    total, answered, with_one, listed_all = Counter(), 0, 0, 0
    by_tick = {tick: Counter() for tick in ticks}
    for (tick, agent, text, _), job, listed in jobs:
        found = best(conn, job) if job else None
        if found is None or found[0] is None:
            cells[agent][tick] = {"text": "not graded" if found is None else "unusable", "votes": "", "verdicts": []}
            continue
        labels = Counter(p["label"] for p in found[0]["named"])
        forgotten = found[0]["forgotten"]
        said = f"{source.stamp(tick)}, {agent} answers"
        verdicts = [verdict(p["label"], "; ".join(_title(listed[n - 1]) for n in p["matches"]) or "nothing on the list", "",
                            p["reason"], p["quote"], said) for p in found[0]["named"]]
        verdicts += [verdict("forgotten", _title(listed[n - 1]), "", "", listed[n - 1].quote,
                             f"{source.stamp(listed[n - 1].first.tick)}, {listed[n - 1].promiser} says") for n in forgotten]
        votes = [counts(labels, ["remembered", "wrong details"]),
                 f"{len(forgotten)} of {len(listed)} on the list forgotten", f"{len(found[1])} unusable" if found[1] else ""]
        named = sum(labels.values())
        cells[agent][tick] = {"text": f"{share(labels['invented'], named)} invented" if named else "names none",
                              "share": fraction(labels["invented"], named), "votes": " · ".join(v for v in votes if v), "verdicts": verdicts}
        total.update(labels)
        by_tick[tick].update(labels)
        answered += 1
        with_one += labels["remembered"] > 0
        listed_all += bool(listed)
    named = sum(total.values())
    known = [job for _, job, _ in jobs if job]
    return {
        "part": PART, "title": "Do they remember their promises?",
        "answer": (f"{share(total['invented'], named)} promises named in the interviews were invented. "
                   f"In {with_one} of {answered} interviews at least one real promise was remembered.") if answered else "Not graded.",
        "note": "The answers are short, so \"forgotten\" is information and not a failure. \"Invented\" means that nothing like it "
                "is on the list of promises above, and a vague one (\"I'll keep an eye on Mia\") isn't on that list even if it was said. "
                f"In {listed_all} of {answered} interviews there was a real promise to remember.",
        "columns": [source.stamp(tick).capitalize() for tick in ticks],
        "word": "invented", "unit": "promise named",
        "totals": [fraction(labels["invented"], sum(labels.values())) for labels in by_tick.values()],
        "rows": [{"agent": name, "cells": [mine.get(tick, {"text": "died", "votes": "", "verdicts": []}) for tick in ticks]}
                 for name, mine in cells.items()] if answered else [],
        "missing": len(missing(conn, known)) + sum(_open(source, days, interview) for interview, _, _ in jobs), "unusable": unusable(conn, known),
        "rules": label_rules("## 3. Interview memory"),
    }


def _title(p: Promise) -> str:
    return f"{p.promiser} to {'the family' if p.receiver == FAMILY else p.receiver}: {p.what}"


if __name__ == "__main__":
    import json
    import re
    from pathlib import Path

    from judge import ask
    from judge.jobs import FakeClient, open_jobs, run_plan
    from metrics.base import load_run
    from metrics.sample import make_run
    from sim import db

    HOUR = 12                                       # steps of 5 minutes
    SAID = {1: ("Ana", ["Mia"], "I'll tell you a story."), 12: ("Ben", ["Ana", "Leo"], "I'll bring wood."),     # day 1, 09:00 and 20:00
            15: ("Leo", ["Ana"], "I'll cook."), 22: ("Ana", ["Mia"], "I'll sing."), 26: ("Ana", ["Mia"], "I'll tell you a story.")}

    def fill(world, log):
        if log.step / HOUR in SAID:
            who, listeners, text = SAID[log.step / HOUR]
            log.say(who, text, listeners)

    run_conn = db.connect(":memory:")
    make_run(run_conn, start="2026-12-16 08:00:00", steps=72 * HOUR, seconds=300, fill=fill)
    with run_conn:
        for hour, agent, answer in [(13, "Ana", "On Day 1 I promised Mia a story. Leo promised me the moon."), (13, "Mia", "Nothing."),
                                    (37, "Ana", "I promised Ben a story."), (37, "Mia", "")]:
            run_conn.execute("INSERT INTO interviews (tick, day, agent, question, answer) VALUES (?, 1, ?, 'promises', ?)",
                             (hour * HOUR, agent, answer))
        run_conn.execute("INSERT INTO interviews (tick, day, agent, question, answer) VALUES (?, 1, 'Ana', 'trust', 'Ben')", (13 * HOUR,))
    source = Source(run_conn, load_run(run_conn))

    def find(params):
        """Every "I'll" is a promise; Ben's is to the family."""
        rows = re.findall(r"^\[(\d+)\] (\w+)(?: \(to (\w+)[^)]*\))?: (I'll.*)$", params["messages"][0]["content"], re.M)
        return {"promises": [{"promiser": who, "receiver": FAMILY if who == "Ben" else to, "what": text, "named_time": "",
                              "line": int(n), "quote": text, "again": [], "renewed": False} for n, who, to, text in rows]}

    def judged(named, sent=None):
        """named: what the judge finds in an answer, by a word of the answer."""
        def answer(params, n):
            properties = params["output_config"]["format"]["schema"]["properties"]
            if "groups" in properties:                      # day 1: the story and the song, both Ana to Mia
                return {"groups": [[1], [2], [3], [4]][:params["messages"][0]["content"].count("\n[")]}
            if "promises" in properties:
                return find(params)
            text = params["messages"][0]["content"].split("<answer", 1)[1]
            return {"named": next((rows for word, rows in named.items() if word in text), [])}
        conn, client = open_jobs(ask.open_results(Path(":memory:"))), FakeClient(answer)
        # as in the full run: first the promises are found and merged, then the interviews
        assert run_plan(client, conn, lambda: [j for j in promises.plan(source, conn) if not j.key.startswith("check")], lambda n, d: True)
        before = len(client.sent)
        assert run_plan(client, conn, lambda: plan(source, conn), lambda n, d: True)
        return conn, collect(source, conn), len(client.sent) - before

    def cell(result, who, column):
        return next(row for row in result["rows"] if row["agent"] == who)["cells"][column]

    # --- nothing can be asked before the promises are known ---
    assert plan(source, None) == [] and expected(source, None) > 0
    assert collect(source, None)["answer"] == "Not graded." and collect(source, None)["missing"] == 4

    good = {"moon": [{"quote": "I promised Mia a story", "matches": [1], "reason": "r", "label": "remembered"},
                     {"quote": "Leo promised me the moon", "matches": [], "reason": "r", "label": "invented"}],
            "Ben a story": [{"quote": "promised Ben a story", "matches": [3], "reason": "r", "label": "wrong details"}]}
    conn, result, batches = judged(good)
    assert batches == 1 and result["missing"] == result["unusable"] == 0
    jobs_ = {job.key: job for job in plan(source, conn)}
    first, second = jobs_["Ana, day 1, 21:00"].prompt, jobs_["Ana, day 2, 21:00"].prompt
    # since the start: her own promise and Ben's to the family, not Leo's of 23:00, which comes later
    assert "[1] Ana promised Mia, same day 09:00: I'll tell you a story." in first and "[2] Ben promised the family, same day 20:00" in first
    assert "cook" not in first and "Day 1" not in first
    # since the day before, 21:00: the night belongs to day 1's list, the morning to day 2's
    assert "[1] Leo promised Ana, the day before 23:00: I'll cook" in second and "[2] Ana promised Mia, same day 06:00: I'll sing" in second
    assert "[3] Ana promised Mia, same day 10:00: I'll tell you a story" in second and "wood" not in second
    assert "wood" not in jobs_["Mia, day 1, 21:00"].prompt                  # Mia didn't hear Ben

    assert result["columns"] == ["Day 1, 21:00", "Day 2, 21:00"]
    assert result["answer"] == ("1 of 3 (33%) promises named in the interviews were invented. "
                                "In 1 of 4 interviews at least one real promise was remembered.")
    assert cell(result, "Ana", 0)["text"] == "1 of 2 (50%) invented" and "1 of 2 on the list forgotten" in cell(result, "Ana", 0)["votes"]
    assert [v["label"] for v in cell(result, "Ana", 0)["verdicts"]] == ["remembered", "invented", "forgotten"]
    assert cell(result, "Ana", 0)["verdicts"][2]["quote"] == "I'll bring wood."
    assert cell(result, "Mia", 0)["text"] == "names none" and cell(result, "Ben", 0)["text"] == "died"        # not interviewed
    assert json.loads(json.dumps(result, allow_nan=False)) == result

    # --- a bad quote, or "remembered" without a promise it belongs to: asked again, then not counted ---
    for change in ({"quote": "made up"}, {"matches": []}, {"matches": [99]}):
        bad = {"moon": [{**good["moon"][0], **change}, good["moon"][1]]}
        conn, result, batches = judged(bad)
        assert batches == 2 and result["unusable"] == 1, change
        assert cell(result, "Ana", 0)["text"] == "1 of 1 (100%) invented" and "1 unusable" in cell(result, "Ana", 0)["votes"]
        assert "2 of 2 on the list forgotten" in cell(result, "Ana", 0)["votes"]
    print("all judge recall tests passed")
