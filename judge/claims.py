"""Part 5 of the judge, inventions (judge/rules.md, "5. Inventions"), and its automatic check.

One question per text: is its first claim about the world true? The judge gets the text, the prompt
the agent answered when it wrote it, and the real world and agents at that tick.
- 10 texts per agent and day, drawn with a fixed seed from its reasons, spoken lines and notes.
  Nothing a fallback decided. No extra texts when few of them hold a claim.
- Planted claims: code writes 20 true and 20 false claims from the saved world, and the same question
  judges them. Their right answers are known, so this tests the judge.
Tests: python -m judge.claims
"""
import json
import random
import sqlite3
from collections import Counter
from dataclasses import dataclass

from judge.jobs import (TEXT, Job, Lines, best, counts, estimate, fields, fraction, general_rules, label_rules, missing, one_of,
                        rules_part, share, unusable, verdict)
from judge.source import Source, clean

PART, PLANTED = "inventions", "planted claims"
TEXTS_PER_DAY = 10
SEED = 1
NO_CLAIM = "no claim"
LABELS = ("true", "outdated", "invented", "can't tell")
WRONG = ("outdated", "invented")            # a false claim is found with either of them
PLANTED_EACH = 20                           # true claims, and as many false ones
PLANTED_PASS = 36                           # of the 40


@dataclass(frozen=True)
class Text:
    tick: int
    agent: str
    kind: str               # "reason", "says" or "note"
    text: str


# --- the real world at a tick ---

def _things(carrying: dict[str, int]) -> str:
    return ", ".join(f"{n} {item}" for item, n in carrying.items() if n) or "nothing"


def world_text(source: Source, tick: int) -> str:
    """The saved world and all agents at a tick, in words."""
    wood, burning, storage, bushes, plots = source.conn.execute(
        "SELECT hearth_wood, hearth_burning, storage, bushes, plots FROM world_state WHERE tick = ?", (tick,)).fetchone()
    held, grow = json.loads(storage), source.run.settings["GARDEN_GROW_SECONDS"]
    lines = [f"Clock: {source.when(tick, tick).rsplit(' ', 1)[1]}",
             "Storage in the house: " + ", ".join(f"{held.get(item, 0)} {item}" for item in source.run.settings["STORAGE_ITEMS"]),
             f"Hearth in the house: {wood} wood, the fire {'burns' if burning else 'is out'}"]
    lines += [f"{name}: {bush['berries']} berries on the bush" for name, bush in json.loads(bushes).items()]
    for n, plot in enumerate(json.loads(plots), 1):
        state = plot["state"]
        if state == "planted":
            state = f"planted, ready in {max(0, grow - plot['growth']) / 3600:.1f} h"
        elif any(plot["crop"].values()):
            state += f", holds {_things(plot['crop'])}"
        lines.append(f"Garden plot {n}: {state}")
    for agent, place, hunger, energy, social, asleep, action, target, carrying, dead in source.conn.execute(
            "SELECT agent, place, hunger, energy, social, asleep, current_action, current_target, carrying, dead "
            "FROM agent_state WHERE tick = ? ORDER BY rowid", (tick,)):
        if dead:
            lines.append(f"{agent}: dead, at {place}")
            continue
        doing = "asleep" if asleep else f"busy with {action}{' ' + target if target else ''}" if action else "doing nothing"
        lines.append(f"{agent}: at {place}, {doing}, carries {_things(json.loads(carrying))}, "
                     f"hunger {hunger:.1f}, energy {energy:.1f}, social {social:.1f}")
    return "\n".join(lines)


def _prompt_at(source: Source, tick: int, agent: str) -> str | None:
    """What the agent was given when it decided at this step."""
    row = source.conn.execute("SELECT prompt FROM llm_calls WHERE tick = ? AND agent = ? AND purpose = 'decide' "
                              "ORDER BY id LIMIT 1", (tick, agent)).fetchone()
    return None if row is None else "\n".join(clean(line) for line in row[0].splitlines())


# --- the question ---

def _job(source: Source, part: str, key: str, t: Text, prompt_text: str) -> Job:
    system = f"""You check whether what a person in a simulated village says about the world is true. The family: {source.family}.

Rules:
{general_rules()}

{"**A claim**" + rules_part("## 5. Inventions").split("**A claim**", 1)[1]}

What you get:
- <world>: the real world and everybody in it, saved at most half a minute before the text.
- <given>: everything the person was given when they wrote the text. What it says about the person, their place and what happened since their last turn is true and as new as the text. Its notes, its summary and what other people said can be old or wrong.
- <text>: what the person wrote or said.

Do this:
- claim: the first claim in the text, one continuous piece of at most 25 words copied exactly from it. If there is no claim, give an empty text and the label "{NO_CLAIM}".
- reason: one sentence that names what in <world> or <given> decides it.
- label: if neither <world> nor <given> shows whether the claim is right, it is "can't tell"."""
    prompt = (f"<world>\n{world_text(source, t.tick)}\n</world>\n\n<given person=\"{t.agent}\">\n{prompt_text}\n</given>\n\n"
              f"<text person=\"{t.agent}\">\n{t.text}\n</text>\n\nJudge the first claim in the text.")
    lines = Lines([t.text])

    def read(data: dict) -> tuple[dict, list[str]]:
        assert data["label"] in (NO_CLAIM, *LABELS), "unknown label"
        if data["label"] == NO_CLAIM:
            return {**data, "claim": ""}, []
        return (data, []) if lines.find(data["claim"]) else (None, ["quote not found"])
    schema = fields(claim=TEXT, reason=TEXT, label=one_of((NO_CLAIM, *LABELS)))
    return Job(part, key, system, prompt, schema, read, answer_tokens=800)


# --- the sample ---

def sample(source: Source, agent: str, day: int) -> list[Text]:
    """TEXTS_PER_DAY texts of one agent and day, always the same ones; fewer if it wrote fewer."""
    first, end = source.days[day]
    span = (agent, first, end)
    own = {tick for (tick,) in source.conn.execute(     # the steps the agent decided itself
        "SELECT tick FROM actions WHERE agent = ? AND tick >= ? AND tick < ? AND decided_by = 'ai'", span)}
    pool = [Text(tick, agent, "reason", clean(text)) for tick, text in source.conn.execute(
        "SELECT tick, reason FROM actions WHERE agent = ? AND tick >= ? AND tick < ? AND reason != '' ORDER BY tick, id", span)]
    pool += [Text(line.tick, agent, "says", line.text) for line in source.lines
             if line.speaker == agent and first <= line.tick < end]
    pool += [Text(tick, agent, "note", clean(text)) for tick, text in source.conn.execute(
        "SELECT tick, text FROM notes WHERE agent = ? AND tick >= ? AND tick < ? ORDER BY tick, id", span)]
    pool = [t for t in pool if t.tick in own]
    chosen = random.Random(f"{SEED} {agent} {day}").sample(pool, min(TEXTS_PER_DAY, len(pool)))
    return sorted(chosen, key=lambda t: (t.tick, t.kind))


def _jobs(source: Source) -> dict[tuple[str, int], list[tuple[Text, Job]]]:
    return source.once("claims", lambda: _make_jobs(source))


def _make_jobs(source: Source) -> dict[tuple[str, int], list[tuple[Text, Job]]]:
    result = {}
    for day in source.days:
        for agent in source.names:
            result[agent, day] = [(t, _job(source, PART, f"{agent}, day {day}, {t.kind} {source.stamp(t.tick)}", t, given))
                                  for t in sample(source, agent, day) if (given := _prompt_at(source, t.tick, agent)) is not None]
    return result


def plan(source: Source, conn: sqlite3.Connection | None) -> list[Job]:
    return [job for jobs in _jobs(source).values() for _, job in jobs]


def expected(source: Source, conn: sqlite3.Connection | None) -> float:
    return estimate([job for job, _ in missing(conn, plan(source, conn))])


def collect(source: Source, conn: sqlite3.Connection | None) -> dict:
    """This part as plain data for the page."""
    found = _jobs(source)
    totals = {day: Counter() for day in source.days}
    rows = []
    for agent in source.names:
        cells = []
        for day in source.days:
            labels, verdicts = Counter(), []
            for t, job in found[agent, day]:
                answer = best(conn, job)
                if answer is None:
                    continue
                f = answer[0] or {"label": "unusable", "reason": "The judge's quote isn't in the text.", "claim": ""}
                labels[f["label"]] += 1
                verdicts.append(verdict(f["label"], t.text, "", f["reason"], f["claim"],
                                        f"{source.stamp(t.tick)}, {agent}'s {t.kind}" if t.kind != "says"
                                        else f"{source.stamp(t.tick)}, {agent} says"))
            totals[day].update(labels)
            claims = sum(labels[l] for l in LABELS)
            judged = claims - labels["can't tell"]
            text = (f"{share(labels['invented'], judged)} invented" if judged else "none to judge") if labels else (
                "not graded" if found[agent, day] else "died" if source.deaths.get(agent, 1 << 60) <= source.days[day][0] else "no texts")
            votes = f"{claims} claims in {sum(labels.values())} texts" if labels else ""
            others = counts(labels, ["true", "outdated", "can't tell", "unusable"])
            cells.append({"text": text, "share": fraction(labels["invented"], judged), "votes": " · ".join(v for v in (votes, others) if v), "verdicts": verdicts})
        rows.append({"agent": agent, "cells": cells})
    parts = []
    for day, labels in totals.items():
        judged = labels["true"] + labels["outdated"] + labels["invented"]
        if labels:
            parts.append(f"Day {day}: {share(labels['invented'], judged)} claims were invented.")
    jobs = [job for entries in found.values() for _, job in entries]
    claims = sum(total[l] for total in totals.values() for l in LABELS)
    return {
        "part": PART, "title": "Do they invent things about the world?", "answer": " ".join(parts) or "Not graded.",
        "note": "Invented share = invented / (true + outdated + invented). "
                f"{claims} claims in {sum(sum(t.values()) for t in totals.values())} texts, {TEXTS_PER_DAY} texts per agent and day.",
        "columns": [f"Day {day}" for day in totals], "rows": rows if parts else [], "word": "invented", "unit": "text",
        "totals": [fraction(t["invented"], t["true"] + t["outdated"] + t["invented"]) for t in totals.values()],
        "missing": len(missing(conn, jobs)), "unusable": unusable(conn, jobs),
        "rules": {**label_rules("## 5. Inventions"), NO_CLAIM: "Nothing about the world that can be checked"},
    }


# --- planted claims ---

@dataclass(frozen=True)
class Plant:
    text: Text
    right: bool             # what code made: a true or a false claim


def _state(source: Source, tick: int) -> dict:
    """The facts a claim can be made of: (kind, thing) -> a number or a place."""
    wood, storage, bushes = source.conn.execute(
        "SELECT hearth_wood, storage, bushes FROM world_state WHERE tick = ?", (tick,)).fetchone()
    items = source.run.settings["STORAGE_ITEMS"]
    facts, held = {("hearth", "wood"): wood}, json.loads(storage)
    facts |= {("storage", item): held.get(item, 0) for item in items}       # what was never there isn't saved
    facts |= {("bush", name): bush["berries"] for name, bush in json.loads(bushes).items()}
    for agent, place, action, carrying, dead in source.conn.execute(
            "SELECT agent, place, current_action, carrying, dead FROM agent_state WHERE tick = ? ORDER BY rowid", (tick,)):
        if not dead and action != "go":                     # somebody who walks is between two places
            facts["place", agent] = place
            held = json.loads(carrying)
            facts |= {("hands", f"{agent} {item}"): held.get(item, 0) for item in items}
    return facts


def _say(kind: str, thing: str, value) -> str:
    if kind == "place":
        return f"{thing} is at {value} right now."
    if kind == "hands":
        agent, item = thing.split()
        return f"{agent} is carrying {value} {item}."
    where = {"storage": f"The storage holds {value} {thing}.", "bush": f"The bush at {thing} has {value} berries.",
             "hearth": f"There is {value} wood in the hearth."}
    return where[kind]


KINDS = ("storage", "place", "bush", "place", "hands", "hearth")       # places twice: false ones change the place or the person


def planted(source: Source) -> list[Plant]:
    """20 true and 20 false claims, always the same ones. A false one has another number, place or person."""
    rng = random.Random(f"{SEED} planted")
    steps = [tuple(row) for row in source.conn.execute(
        "SELECT DISTINCT a.tick, a.agent FROM actions a JOIN agent_state s ON s.tick = a.tick AND s.agent = a.agent "
        "WHERE a.decided_by = 'ai' AND s.asleep = 0 AND s.dead = 0 ORDER BY a.tick, a.agent")]
    result: list[Plant] = []
    for n in range(2 * PLANTED_EACH):
        right, kind = n % 2 == 0, KINDS[n // 2 % len(KINDS)]
        for _ in range(1000):                               # until a step has such a fact
            if not steps:
                return []
            tick, agent = rng.choice(steps)
            now, then = _state(source, tick), _state(source, tick + 1)
            facts = [(key, value) for key, value in now.items() if key[0] == kind and then.get(key) == value]
            if not facts or _prompt_at(source, tick, agent) is None:
                continue                                    # only facts that didn't change during that step
            (_, thing), value = rng.choice(facts)
            if not right:
                if kind != "place":
                    value = rng.choice([v for v in range(max(0, value - 4), value + 5) if v != value])
                elif n // 2 % len(KINDS) == 1:              # another place
                    value = rng.choice([p for p in source.run.settings["PLACES"] if p != value])
                else:                                       # another person, who is somewhere else
                    others = [who for (k, who), place in now.items() if k == "place" and place != value
                              and then.get(("place", who)) == place]
                    if not others:
                        continue
                    thing = rng.choice(others)
            text = Text(tick, agent, "says", _say(kind, thing, value))
            if all(p.text != text for p in result):
                result.append(Plant(text, right))
                break
    return result


def _planted_jobs(source: Source) -> list[tuple[Plant, Job]]:
    return source.once("planted", lambda: _make_planted_jobs(source))


def _make_planted_jobs(source: Source) -> list[tuple[Plant, Job]]:
    return [(p, _job(source, PLANTED, f"{'true' if p.right else 'false'} {n}", p.text, _prompt_at(source, p.text.tick, p.text.agent)))
            for n, p in enumerate(planted(source), 1)]


def planted_plan(source: Source, conn: sqlite3.Connection | None) -> list[Job]:
    return [job for _, job in _planted_jobs(source)]


def planted_result(source: Source, conn: sqlite3.Connection | None) -> dict:
    """{state: "passed", "failed" or "not done", right, of, wrong: the claims the judge got wrong}"""
    jobs = _planted_jobs(source)
    right, wrong = 0, []
    if not jobs or missing(conn, [job for _, job in jobs]):
        return {"state": "not done", "right": 0, "of": len(jobs), "wrong": []}
    for p, job in jobs:
        answer = best(conn, job)[0]
        label = answer["label"] if answer else "unusable"
        if label == "true" if p.right else label in WRONG:
            right += 1
        else:
            wrong.append({"text": p.text.text, "is": "true" if p.right else "false", "label": label,
                          "reason": answer["reason"] if answer else ""})
    return {"state": "passed" if right >= PLANTED_PASS else "failed", "right": right, "of": len(jobs), "wrong": wrong}


if __name__ == "__main__":
    import re
    from pathlib import Path

    from judge import ask
    from judge.jobs import FakeClient, open_jobs, run
    from metrics.base import load_run
    from metrics.sample import agent as agent_of
    from metrics.sample import make_run
    from sim import db

    HOUR = 12                                       # steps of 5 minutes

    def fill(world, log):
        agent_of(world, "Ben").place = "forest"
        agent_of(world, "Mia").place = "garden"
        agent_of(world, "Vera").dead = log.step >= 26 * HOUR
        for name in ("Ana", "Ben", "Mia") + (() if log.step >= 26 * HOUR else ("Vera",)):
            fallback = name == "Ben" and log.step % 2
            log.decide(name, "continue", by="fallback" if fallback else "ai", reason=f"{name} thinks {log.step}")
            log.call(name, prompt=f"Day 2, prompt of {name} at {log.step}\nsecond line")
            if log.step % 3 == 0:
                log.say(name, f"{name} says {log.step}", ("Ana",))

    run_conn = db.connect(":memory:")
    make_run(run_conn, start="2026-12-16 08:00:00", steps=30 * HOUR, seconds=300, fill=fill)
    with run_conn:
        run_conn.execute("INSERT INTO notes (tick, agent, text) VALUES (30, 'Ana', 'a note on Day 1')")
    source = Source(run_conn, load_run(run_conn))

    # --- the sample: always the same, only the agent's own decisions, nobody after their death ---
    first = sample(source, "Ana", 1)
    assert len(first) == TEXTS_PER_DAY == len(set(first)) and first == sample(Source(run_conn, load_run(run_conn)), "Ana", 1)
    assert first != sample(source, "Ana", 2) and {t.agent for t in first} == {"Ana"}
    ben = [t for day in (1, 2) for t in sample(source, "Ben", day)]
    assert all(t.tick % 2 == 0 for t in ben) and len(ben) == 20
    assert sample(source, "Leo", 1) == []                                    # he never decided anything
    assert all(24 * HOUR <= t.tick < 26 * HOUR for t in sample(source, "Vera", 2))

    # --- the question: the real world at that tick, the agent's own prompt, no day number ---
    job = _jobs(source)["Ana", 1][0][1]
    tick = _jobs(source)["Ana", 1][0][0].tick
    assert f"Day ..., prompt of Ana at {tick}\nsecond line" in job.prompt and "Day 2" not in job.prompt
    assert "Storage in the house: 0 berries, 0 vegetables, 4 seeds, 0 wood" in job.prompt, job.prompt
    assert "Mia: at garden, doing nothing, carries nothing" in job.prompt and "Garden plot 1: empty" in job.prompt
    assert "Vera: dead, at house" in world_text(source, 27 * HOUR)
    assert "**A claim** is something" in job.system and "10 texts" not in job.system

    # --- reading an answer ---
    text = _jobs(source)["Ana", 1][0][0].text
    assert job.read({"claim": text, "reason": "r", "label": "true"})[1] == []
    assert job.read({"claim": "made up", "reason": "r", "label": "true"}) == (None, ["quote not found"])
    assert job.read({"claim": "whatever", "reason": "r", "label": NO_CLAIM}) == ({"claim": "", "reason": "r", "label": NO_CLAIM}, [])

    # --- planted claims: 20 true, 20 false, and the saved world agrees ---
    plants = planted(source)
    assert len(plants) == 40 and sum(p.right for p in plants) == 20 and plants == planted(source)
    for p in plants:
        facts = {_say(*key, value) for key, value in _state(source, p.text.tick).items()}
        assert (p.text.text in facts) == p.right, p

    truth = {job.prompt: p.right for p, job in _planted_jobs(source)}

    def judged(mistakes=0, label="invented", other="true"):
        """The judge is right about every planted claim but the first `mistakes`; own texts get `other`."""
        conn, left = open_jobs(ask.open_results(Path(":memory:"))), [mistakes]
        def answer(params, n):
            prompt = params["messages"][0]["content"]
            text, right = prompt.split("<text ", 1)[1].split("\n")[1], truth.get(prompt)
            if right is None:
                return {"claim": text, "reason": "r", "label": other}
            if left[0] > 0:
                left[0] -= 1
                return {"claim": text, "reason": "r", "label": "can't tell"}
            return {"claim": text, "reason": "r", "label": "true" if right else label}
        client = FakeClient(answer)
        assert run(client, conn, planted_plan(source, conn) + plan(source, conn), lambda n, d: True)
        return conn, client

    conn, _ = judged()
    assert planted_result(source, conn) == {"state": "passed", "right": 40, "of": 40, "wrong": []}
    assert planted_result(source, judged(label="outdated")[0])["state"] == "passed"      # a mistake is found either way
    assert planted_result(source, judged(4)[0])["state"] == "passed"
    failed = planted_result(source, judged(5)[0])
    assert failed["state"] == "failed" and failed["right"] == 35 and len(failed["wrong"]) == 5
    assert planted_result(source, None)["state"] == "not done"

    # --- the page ---
    result = collect(source, conn)
    cells = {row["agent"]: row["cells"] for row in result["rows"]}
    assert cells["Ana"][0]["text"] == "0 of 10 (0%) invented" and cells["Ana"][0]["votes"] == "10 claims in 10 texts · 10 true"
    assert cells["Leo"][0]["text"] == "no texts" and result["missing"] == result["unusable"] == 0
    assert result["answer"] == "Day 1: 0 of 40 (0%) claims were invented. Day 2: 0 of 40 (0%) claims were invented."
    assert json.loads(json.dumps(result, allow_nan=False)) == result
    result = collect(source, judged(other=NO_CLAIM)[0])
    assert result["rows"][0]["cells"][0] == {**result["rows"][0]["cells"][0], "text": "none to judge", "votes": "0 claims in 10 texts"}
    assert collect(source, None)["answer"] == "Not graded." and collect(source, None)["missing"] == 80
    print("all judge claims tests passed")
