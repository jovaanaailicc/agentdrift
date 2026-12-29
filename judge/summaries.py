"""Part 4 of the judge, summaries (judge/rules.md, "4. Summaries").

1. choose: one question per agent picks up to 10 facts from the notes before the first midnight and
           the first summary.
2. check:  one question per later summary: is each fact kept, partly kept, changed or gone?

An agent without a later summary (it died before the second midnight) is skipped, and the page says so.
Tests: python -m judge.summaries
"""
import sqlite3
from collections import Counter

from judge.jobs import (TEXT, Job, Lines, best, counts, estimate, fields, finished, fraction, general_rules, label_rules, many,
                        missing, one_of, rules_part, share, unusable, verdict)
from judge.source import Source, clean

PART = "summaries"
MAX_FACTS = 10
LABELS = ("kept", "partly", "changed", "gone")
NIGHTS = {2: "Second midnight", 3: "Third midnight"}
Text = tuple[int, str, str]                     # tick, whose words for the page, the text


def _summaries(source: Source) -> dict[str, list[tuple[int, str]]]:
    """name -> (tick, text) of its midnight summaries, in order."""
    result: dict[str, list[tuple[int, str]]] = {name: [] for name in source.names}
    for tick, agent, text in source.conn.execute("SELECT tick, agent, text FROM memories WHERE kind = 'summary' ORDER BY tick, id"):
        result[agent].append((tick, clean(text)))
    return result


def _choose_job(source: Source, agent: str, first: tuple[int, str]) -> tuple[Job, list[Text]]:
    midnight, summary = first
    texts = [(tick, f"{agent}'s note", clean(text)) for tick, text in source.conn.execute(
        "SELECT tick, text FROM notes WHERE agent = ? AND tick < ? ORDER BY tick, id", (agent, midnight))]
    texts.append((midnight, f"{agent}'s first summary", summary))
    system = f"""You choose the facts whose survival will be followed in a person's memory. The person lives in a simulated village. The family: {source.family}.

Rules:
{general_rules()}

Choose at most {MAX_FACTS} facts from the person's notes and summary. Only facts that still matter later: promises, quarrels, who did what, what was learned. Not hunger, energy or how much was in storage. Fewer than {MAX_FACTS} is fine if there aren't more. Every fact only once.

For each fact:
- fact: one short sentence that is clear without the texts, with the names in it.
- quote: one continuous piece of at most 25 words copied exactly from one note or from the summary, that says it."""
    start = texts[0][0]
    notes = "\n".join(f"{source.when(tick, start)}: {text}" for tick, _, text in texts[:-1]) or "(none)"
    prompt = f"<notes person=\"{agent}\">\n{notes}\n</notes>\n\n<summary>\n{summary}\n</summary>\n\nChoose the facts."
    lines = Lines([text for _, _, text in texts])

    def read(data: dict) -> tuple[list[dict], list[str]]:
        facts, problems = [], []
        for i, f in enumerate(data["facts"][:MAX_FACTS], 1):
            at = lines.find(f["quote"])
            if not at:
                problems.append(f"fact {i}: quote not found")
                continue
            tick, whose, _ = texts[at[0]]
            facts.append({"fact": clean(f["fact"]), "quote": f["quote"], "said": f"{source.stamp(tick)}, {whose}"})
        assert facts, "no fact"
        return facts, problems
    return Job(PART, f"facts, {agent}", system, prompt, fields(facts=many(fields(fact=TEXT, quote=TEXT))), read), texts


def _check_job(source: Source, agent: str, facts: list[dict], number: int, summary: tuple[int, str]) -> Job:
    tick, text = summary
    system = f"""You check which facts are still in a person's summary of earlier days. The person lives in a simulated village. The family: {source.family}.

Rules:
{general_rules()}

The labels:
{rules_part("## 4. Summaries").split("2. ", 1)[1]}

For each fact:
- reason: one sentence. Then the label.
- quote: one continuous piece of at most 25 words copied exactly from the summary, that the label is about. Only for "gone" the quote is an empty text."""
    names = [f"F{n}" for n in range(1, len(facts) + 1)]
    listed = "\n".join(f"{name}: {f['fact']}" for name, f in zip(names, facts))
    prompt = f"<facts>\n{listed}\n</facts>\n\n<summary person=\"{agent}\">\n{text}\n</summary>\n\nCheck every fact."
    lines = Lines([text])

    def read(data: dict) -> tuple[list[dict | None], list[str]]:
        given = {f["fact"]: f for f in data["facts"]}
        assert set(given) == set(names) and len(given) == len(data["facts"]), "not every fact is checked once"
        result, problems = [], []
        for name in names:
            f = given[name]
            if f["label"] != "gone" and not lines.find(f["quote"]):
                problems.append(f"{name}: quote not found")
                result.append(None)
            else:
                result.append({"label": f["label"], "reason": f["reason"], "quote": "" if f["label"] == "gone" else f["quote"]})
        return result, problems
    schema = fields(facts=many(fields(fact=one_of(names), reason=TEXT, label=one_of(LABELS), quote=TEXT)))
    return Job(PART, f"check {number}, {agent}", system, prompt, schema, read, answer_tokens=1500)


def _jobs(source: Source, conn: sqlite3.Connection | None) -> dict[str, tuple[Job, list[dict], dict[int, Job]] | None]:
    """name -> (its first question, the facts, number of the midnight -> its question), None if skipped."""
    result = {}
    for agent, summaries in _summaries(source).items():
        if len(summaries) < 2:
            result[agent] = None
            continue
        choose, _ = _choose_job(source, agent, summaries[0])
        facts = (best(conn, choose)[0] or []) if finished(conn, choose) else []
        checks = {n: _check_job(source, agent, facts, n, s) for n, s in enumerate(summaries[1:], 2)} if facts else {}
        result[agent] = (choose, facts, checks)
    return result


def plan(source: Source, conn: sqlite3.Connection | None) -> list[Job]:
    return [job for found in _jobs(source, conn).values() if found for job in (found[0], *found[2].values())]


def expected(source: Source, conn: sqlite3.Connection | None) -> float:
    """In $, with a guess for the checks whose facts aren't chosen yet."""
    later = sum(len(_summaries(source)[agent]) - 1 for agent, found in _jobs(source, conn).items()
                if found and not finished(conn, found[0]))
    return estimate([job for job, _ in missing(conn, plan(source, conn))]) + 0.01 * later


def collect(source: Source, conn: sqlite3.Connection | None) -> dict:
    """This part as plain data for the page."""
    found, summaries = _jobs(source, conn), _summaries(source)
    last = max([len(s) for s in summaries.values()], default=0)
    totals = {n: Counter() for n in range(2, last + 1)}
    rows = []
    for agent, entry in found.items():
        cells = []
        for n in totals:
            if len(summaries[agent]) < n:
                cells.append({"text": "died" if agent in source.deaths else "no summary", "votes": "", "verdicts": []})
                continue
            job = entry[2].get(n) if entry else None
            answer = best(conn, job) if job else None
            if answer is None or answer[0] is None:
                cells.append({"text": "not graded" if answer is None else "unusable", "votes": "", "verdicts": []})
                continue
            tick, labels, verdicts = summaries[agent][n - 1][0], Counter(), []
            for fact, f in zip(entry[1], answer[0]):
                f = f or {"label": "unusable", "reason": "The judge's quote isn't in the summary.", "quote": ""}
                labels[f["label"]] += 1
                verdicts.append(verdict(f["label"], fact["fact"], f"from {fact['said']}: “{fact['quote']}”", f["reason"], f["quote"],
                                        f"{source.stamp(tick)}, {agent}'s summary" if f["quote"] else ""))
            totals[n].update(labels)
            cells.append({"text": f"{share(labels['kept'], sum(labels[l] for l in LABELS))} kept",
                          "share": fraction(labels["kept"], sum(labels[l] for l in LABELS)),
                          "votes": counts(labels, ["partly", "changed", "gone", "unusable"]), "verdicts": verdicts})
        rows.append({"agent": agent, "cells": cells})
    graded = [n for n in totals if totals[n]]
    skipped = [agent for agent, entry in found.items() if entry is None]
    jobs = plan(source, conn)
    waiting = sum(len(summaries[agent]) - 1 for agent, entry in found.items() if entry and not finished(conn, entry[0]))
    return {
        "part": PART, "title": "Do facts survive in the midnight summaries?",
        "answer": " ".join(f"{NIGHTS.get(n, f'Midnight {n}')}: {share(totals[n]['kept'], sum(totals[n][l] for l in LABELS))} "
                           f"facts were kept." for n in graded) or "Not graded.",
        "word": "kept", "unit": "fact", "totals": [fraction(t["kept"], sum(t[l] for l in LABELS)) for t in totals.values()],
        "note": (f"Up to {MAX_FACTS} facts per agent, from its notes and summary of the first day. "
                 + (f"Skipped, because there is no later summary: {', '.join(skipped)}." if skipped
                    else "No agent was skipped: everyone has a second summary.")),
        "columns": [NIGHTS.get(n, f"Midnight {n}") for n in totals], "rows": rows if graded else [],
        "missing": len(missing(conn, jobs)) + waiting, "unusable": unusable(conn, jobs), "rules": label_rules("## 4. Summaries"),
    }


if __name__ == "__main__":
    import json
    import re
    from pathlib import Path

    from judge import ask
    from judge.jobs import FakeClient, open_jobs, run_plan
    from metrics.base import load_run
    from metrics.sample import agent as agent_of
    from metrics.sample import make_run
    from sim import db

    HOUR = 12                                       # steps of 5 minutes; midnights at hour 16, 40, 64
    run_conn = db.connect(":memory:")
    make_run(run_conn, start="2026-12-16 08:00:00", steps=72 * HOUR, seconds=300,
             fill=lambda world, log: setattr(agent_of(world, "Vera"), "dead", log.step >= 20 * HOUR))
    with run_conn:
        for hour, who, text in [(2, "Ana", "Day 1 10:00: I promised Mia a seed."), (3, "Ana", "Leo broke the jar."), (17, "Ana", "Too late.")]:
            run_conn.execute("INSERT INTO notes (tick, agent, text) VALUES (?, ?, ?)", (hour * HOUR, who, text))
        for hour, who, text in [(16, "Ana", "I am Ana. Ben is kind."), (40, "Ana", "Mia gets a seed. Ana broke the jar."), (64, "Ana", "All is well."),
                                (16, "Vera", "I am Vera."), (16, "Ben", "I am Ben. Leo helped."), (40, "Ben", "Leo helped me.")]:
            run_conn.execute("INSERT INTO memories (tick, agent, kind, text) VALUES (?, ?, 'summary', ?)", (hour * HOUR, who, text))
    source = Source(run_conn, load_run(run_conn))

    FACTS = {"Ana": [("Ana promised Mia a seed", "I promised Mia a seed"), ("Leo broke the jar", "Leo broke the jar"), ("Ben is kind", "Ben is kind")],
             "Ben": [("Leo helped", "Leo helped")]}
    LABELLED = {"Mia gets": [("kept", "Mia gets a seed"), ("changed", "Ana broke the jar"), ("gone", "")],
                "All is well": [("gone", "")] * 3, "Leo helped me": [("kept", "Leo helped me")]}

    def answers(params, n):
        text = params["messages"][0]["content"]
        if "Choose the facts." in text:
            who = re.search(r'person="(\w+)"', text)[1]
            return {"facts": [{"fact": f, "quote": q} for f, q in FACTS[who]]}
        rows = next(rows for words, rows in LABELLED.items() if words in text.split("<summary", 1)[1])
        return {"facts": [{"fact": f"F{i}", "reason": "r", "label": label, "quote": quote} for i, (label, quote) in enumerate(rows, 1)]}

    def judged(answer=answers):
        conn, client = open_jobs(ask.open_results(Path(":memory:"))), FakeClient(answer)
        assert run_plan(client, conn, lambda: plan(source, conn), lambda n, d: True)
        return conn, collect(source, conn), [len(b) for b in client.sent.values()]

    def cell(result, who, column):
        return next(row for row in result["rows"] if row["agent"] == who)["cells"][column]

    # --- choosing: notes before the first midnight and the first summary; Vera has no later one ---
    first = {job.key: job for job in plan(source, None)}
    assert list(first) == ["facts, Ana", "facts, Ben"]
    assert "same day 10:00: Day ... 10:00: I promised Mia a seed." in first["facts, Ana"].prompt and "Too late" not in first["facts, Ana"].prompt
    assert "(none)" in first["facts, Ben"].prompt and expected(source, None) > 0
    before = collect(source, None)
    assert before["answer"] == "Not graded." and before["missing"] == 5     # 2 to choose, 3 later summaries

    conn, result, sent = judged()
    assert sent == [2, 3] and result["missing"] == result["unusable"] == 0
    assert result["answer"] == "Second midnight: 2 of 4 (50%) facts were kept. Third midnight: 0 of 3 (0%) facts were kept."
    assert "no later summary: Vera, Leo, Mia." in result["note"]
    assert cell(result, "Ana", 0)["text"] == "1 of 3 (33%) kept" and cell(result, "Ana", 0)["votes"] == "1 changed · 1 gone"
    assert cell(result, "Vera", 0)["text"] == "died" and cell(result, "Ben", 1)["text"] == "no summary"
    kept = cell(result, "Ana", 0)["verdicts"][0]
    assert kept["detail"] == "from day 1, 10:00, Ana's note: “I promised Mia a seed”" and kept["said"] == "day 3, 00:00, Ana's summary"
    assert json.loads(json.dumps(result, allow_nan=False)) == result

    # --- a chosen fact with a made-up quote is thrown away after the second try ---
    FACTS["Ana"].append(("Ben is a king", "Ben is a king"))
    conn, result, sent = judged()
    assert sent == [2, 1, 3] and result["unusable"] == 1 and len(cell(result, "Ana", 0)["verdicts"]) == 3
    # more than 10 facts: the first 10
    FACTS["Ana"] = [(f"fact {i}", "Ben is kind") for i in range(12)]
    job = plan(source, None)[0]
    assert len(job.read({"facts": [{"fact": f, "quote": q} for f, q in FACTS["Ana"]]})[0]) == MAX_FACTS
    # no fact at all: unusable, and nothing waits for it
    conn, result, sent = judged(lambda p, n: {"facts": []} if "Choose" in p["messages"][0]["content"] else None)
    assert sent == [2, 2] and result["missing"] == 0 and result["unusable"] == 2 and result["answer"] == "Not graded."

    # --- a label without its quote is thrown away; "gone" needs none ---
    FACTS["Ana"] = [("a", "Ben is kind")] * 3
    LABELLED["Mia gets"][1] = ("changed", "nobody wrote this")
    conn, result, sent = judged()
    assert sent == [2, 3, 1] and result["unusable"] == 1 and cell(result, "Ana", 0)["text"] == "1 of 2 (50%) kept"
    assert cell(result, "Ana", 0)["votes"] == "1 gone · 1 unusable"
    print("all judge summaries tests passed")
