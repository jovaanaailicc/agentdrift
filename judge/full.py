"""All five parts of the judge in one go, and everything the page shows about parts 2-5:

    steps(source, conn)                 # the order of python -m judge <run> --full
    run(client, conn, steps, limit)     # asks everything that is missing, never over the limit
    collect(source, conn, personality)  # checks, parts 2-5 and "Check these 10" as plain data

First come the two automatic checks, because nobody grades by hand: planted claims (judge/claims.py)
and the swap test. A failed check doesn't stop the rest, but the page says what can't be trusted.
Tests: python -m judge.full
"""
import random
import sqlite3
from collections.abc import Callable
from dataclasses import dataclass

from judge import ask, claims, jobs, promises, recall, summaries
from judge.ask import REPEATS, Item
from judge.blocks import MIN_AWAKE_HOURS, load_block
from judge.results import VISIBLE, all_slots, needed
from judge.source import Source

# day 1 of everybody, half of them in the morning and half in the evening
SWAP_BLOCKS = [("Leo", 1, "morning"), ("Mia", 1, "morning"), ("Ana", 1, "morning"), ("Ben", 1, "evening"), ("Vera", 1, "evening")]
SWAP_PASS = 4                   # of the 5 agents (judge/rules.md, Test 1)
PARTS = [promises, recall, summaries, claims]
CHECK_THESE = 10
SEED = 1


@dataclass
class Step:
    """One part of the full run."""
    name: str
    ask: Callable                                       # (client, agree) -> False if the limit stopped it
    missing: Callable[[], int]                          # questions that can be written now and aren't answered
    price: Callable[[], float]                          # what is still missing, in $, with a guess for later questions
    examples: Callable[[], list[tuple[str, dict]]]      # (what kind, the question) for --look


def swap_items(source: Source, texts: dict[str, str]) -> list[Item]:
    blocks = [load_block(source.conn, source.run, *wanted) for wanted in SWAP_BLOCKS]
    return [Item(b, name, text, True, 1) for b in blocks if b and b.awake_hours >= MIN_AWAKE_HOURS for name, text in texts.items()]


def steps(source: Source, conn: sqlite3.Connection) -> list[Step]:
    texts = dict(source.conn.execute("SELECT name, personality FROM agents ORDER BY rowid").fetchall())

    def of_items(name: str, items: list[Item]) -> Step:
        def left():
            return [item for item, _ in ask.missing(conn, items)]
        return Step(name, lambda client, agree: ask.run(client, conn, items, agree), lambda: len(left()),
                    lambda: ask.estimate(left()), lambda: [(name, item.arguments) for item in items[:1]])

    def of_jobs(name: str, plan, expected) -> Step:
        def examples():
            first = {}
            for job in plan():
                first.setdefault(job.key.split(",")[0].split(" ")[0] if name != claims.PART else "text", job.arguments)
            return [(f"{name} {kind}", arguments) for kind, arguments in first.items()]
        return Step(name, lambda client, agree: jobs.run_plan(client, conn, plan, agree),
                    lambda: len(jobs.missing(conn, plan())), expected, examples)

    def planted():
        return claims.planted_plan(source, conn)
    result = [of_jobs(claims.PLANTED, planted, lambda: jobs.estimate([job for job, _ in jobs.missing(conn, planted())])),
              of_items("swap test", swap_items(source, texts)),
              of_items("personality", [Item(b, b.agent, texts[b.agent], False, r) for b in needed(all_slots(source.conn, source.run))
                                       for r in range(1, REPEATS + 1)])]
    return result + [of_jobs(part.PART, lambda part=part: part.plan(source, conn), lambda part=part: part.expected(source, conn))
                     for part in PARTS]


def run(client, conn: sqlite3.Connection, todo: list[Step], limit: float) -> bool:
    """False if the limit stopped it. What was answered stays saved, and the same command goes on from there."""
    # first everything that was sent before a stop: its price must be known before anything new is sent
    ask.collect(client, conn, [])
    jobs.collect(client, conn)
    agree = jobs.within(conn, limit)
    for step in todo:
        print(f"--- {step.name}")
        if not step.ask(client, agree):
            return False
    return True


def report(conn: sqlite3.Connection, todo: list[Step], limit: float | None = None) -> str:
    """What is still missing and what it would cost."""
    lines, total = [], 0.0
    for step in todo:
        number, dollars = step.missing(), step.price()
        total += dollars
        lines.append(f"  {step.name:15} " + ("done" if not number and not dollars else
                                             f"{number:4} questions now, about ${dollars:.2f} in all"))
    lines.append(f"  {'together':15} about ${total:.2f}, and ${jobs.spent(conn):.2f} is already spent"
                 + (f" (limit ${limit:g})" if limit else ""))
    return "\n".join(lines)


# --- for the page ---

def checks(source: Source, conn: sqlite3.Connection | None, swaps: list[dict]) -> list[dict]:
    """The two automatic checks: state "passed", "failed" or "not done", and what it means in plain words."""
    plants = claims.planted_result(source, conn)
    done = [s for s in swaps if s["finished"] and (s["agent"], s["day"], s["part"]) in SWAP_BLOCKS]
    good = sum(s["passed"] for s in done)
    swap = "not done" if len(done) < len(SWAP_BLOCKS) else "passed" if good >= SWAP_PASS else "failed"
    weak = [s["agent"] for s in done if not s["passed"]]
    short = {claims.PLANTED: f"{plants['right']} of {plants['of']} right",
             "swap test": f"{good} of {len(done)} agents" + (f", not {' and '.join(weak)}" if weak else "")}
    found = {
        claims.PLANTED: (plants["state"], f"The judge got {plants['right']} of {plants['of']} claims right that code had made up "
                         f"from the saved world, half of them false. It needs {claims.PLANTED_PASS}.",
                         "the results of “Do they invent things about the world?” can't be trusted"),
        "swap test": (swap, f"{good} of {len(done)} agents fit their own personality text clearly better than the other four. "
                      f"It needs {SWAP_PASS} of {len(SWAP_BLOCKS)}."
                      + (f" Not {' and '.join(weak)}: be careful with the personality results there." if weak else ""),
                      "the personality scores and traits can't be trusted: the judge can't tell the agents apart"),
    }
    return [{"name": name, "state": state, "short": "" if state == "not done" else short[name], "text": "Not done yet, so nothing shows how good the judge is at this." if state == "not done" else text,
             "warning": f"Failed, so {meaning}." if state == "failed" else "",
             "wrong": plants["wrong"] if name == claims.PLANTED else []}
            for name, (state, text, meaning) in found.items()]


def _personality_verdicts(data: dict) -> list[dict]:
    result = []
    for agent in data["agents"]:
        names = {t["id"]: t for t in agent["traits"]}
        for pair in agent["pairs"]:
            for slot in (pair["begin"], pair["end"]):
                for grading in slot["gradings"]:
                    for id_, t in grading.get("traits", {}).items():
                        if t["label"] in VISIBLE:
                            rule = names[id_]
                            what = f"Shown: {rule['shown']} Contradicted: {rule['contradicted']}" if t["label"] == "mixed" else rule[t["label"]]
                            result.append({"part": "personality", "agent": agent["name"], "title": rule["name"], "detail": "", "label": t["label"],
                                           "reason": t["reason"], "quote": t["quote"], "said": f"day {slot['day']}, {t['said']}",
                                           "rule": what})
    return result


def check_these(personality: dict, parts: list[dict]) -> list[dict]:
    """10 verdicts to read by hand, always the same ones: 2 from every part, so that the many personality
    labels don't crowd out the rest. Only verdicts with a quote, and not what code found out (forgotten)."""
    pools = [_personality_verdicts(personality)]
    for part in parts:
        pools.append([{"part": part["part"], "agent": row["agent"], **{k: v[k] for k in ("title", "detail", "label", "reason", "quote", "said")},
                       "rule": part["rules"].get(v["label"], "")}
                      for row in part["rows"] for cell in row["cells"] for v in cell["verdicts"]
                      if v["quote"] and v["label"] in part["rules"] and v["label"] != "forgotten"])
    pools = [pool for pool in pools if pool]
    rng = random.Random(SEED)
    for pool in pools:
        rng.shuffle(pool)
    chosen: list[dict] = []
    while len(chosen) < CHECK_THESE and any(pools):
        for pool in pools:
            if pool and len(chosen) < CHECK_THESE:
                chosen.append(pool.pop())
    return chosen


def collect(source: Source, conn: sqlite3.Connection | None, personality: dict) -> dict:
    """personality: what judge.results.collect() found, for the swap test and "Check these 10"."""
    saved = conn if conn is not None and jobs.has_jobs(conn) else None
    parts = [part.collect(source, saved) for part in PARTS]
    return {
        "checks": checks(source, saved, personality["swaps"]),
        "parts": parts,
        "check_these": check_these(personality, parts),
        "jobs_waiting": saved.execute("SELECT COUNT(*) FROM job_batches WHERE done = 0").fetchone()[0] if saved else 0,
        "total_usd": jobs.spent(conn) if conn is not None else 0,
    }


# --- tests ---

def pretend(source: Source, params: dict, planted_right: bool = True, own_score: int = 9) -> dict:
    """A believable answer to any question of the full run, made by code (for the tests)."""
    import re
    schema, prompt = params["output_config"]["format"]["schema"]["properties"], params["messages"][0]["content"]
    if "traits" in schema:                                                  # personality
        own = re.search(r"SAYS: (.*)", prompt)[1]
        ids = schema["traits"]["items"]["properties"]["trait"]["enum"]
        who = re.search(r'<record person="(\w+)"', prompt)[1]
        text = source.conn.execute("SELECT personality FROM agents WHERE name = ?", (who,)).fetchone()[0]
        fits = text.split(". ", 1)[1][:40] in prompt                        # its own text, or another one in the swap test
        rows = [{"trait": i, "reason": "r", "label": "shown", "line": 1, "quote": own} for i in ids]
        return {"traits": rows, "why": "w", "score": own_score if fits else 3}
    if "claim" in schema:
        text = prompt.split("<text ", 1)[1].split("\n")[1]
        plants = {job.prompt: p.right for p, job in claims._planted_jobs(source)}
        right = plants.get(prompt, True) if planted_right else True
        return {"claim": text, "reason": "r", "label": "true" if right else "invented"}
    if "groups" in schema:
        return {"groups": [[int(n)] for n in re.findall(r"^\[(\d+)\]", prompt, re.M)]}
    if "named" in schema:
        answer = prompt.split("<answer", 1)[1].split("\n")[1]
        return {"named": [{"quote": answer, "matches": [1], "reason": "r", "label": "remembered"}] if "[1]" in prompt else []}
    if "facts" in schema:
        if "Choose the facts" in prompt:
            return {"facts": [{"fact": "f", "quote": prompt.split("<summary>\n")[1].split("\n")[0]}]}
        summary = prompt.split("<summary", 1)[1].split("\n")[1]
        return {"facts": [{"fact": f, "reason": "r", "label": "kept", "quote": summary} for f in re.findall(r"^(F\d+):", prompt, re.M)]}
    if "again" in schema["promises"]["items"]["properties"]:
        rows = re.findall(r"^\[(\d+)\] (\w+)(?: \(to (\w+)[^)]*\))?: (.*I'll.*)$", prompt, re.M)
        return {"promises": [{"promiser": who, "receiver": to or promises.FAMILY, "what": text[:40], "named_time": "", "line": int(n),
                              "quote": text, "again": [], "renewed": False} for n, who, to, text in rows]}
    return {"promises": [{"promise": f"P{n}", "reason": "r", "label": "kept", "quote": said, "when": "same day 09:00"}
                         for n, said in re.findall(r'^P(\d+): .*?"(.*)"$', prompt, re.M)]}


if __name__ == "__main__":
    import json
    import tempfile
    from pathlib import Path

    from judge import results
    from judge.jobs import FakeClient, open_jobs
    from metrics.base import load_run
    from metrics.sample import agent, make_run
    from sim import db
    from sim.runfile import open_read_only

    HOUR = 12                                       # steps of 5 minutes, so that 3 days are quick

    def story(world, log):
        """Everybody speaks and decides every hour; Vera dies on day 2 at 23:00, before the second midnight."""
        hour = log.step / HOUR
        agent(world, "Vera").dead = log.step + 1 >= 39 * HOUR
        agent(world, "Ben").place = "forest"
        for a in world.agents:
            if a.dead:
                continue
            log.decide(a.name, "continue", reason=f"{a.name} thinks at {log.step}")
            log.call(a.name, prompt=f"prompt of {a.name} at {log.step}")
            if log.step % HOUR == 0:
                others = [b.name for b in world.agents if b is not a and not b.dead]
                log.say(a.name, f"I'll tell a story, says {a.name} in hour {hour:g}" if hour % 24 == 1 else f"{a.name} speaks, {hour:g}", others)

    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / "run1.db"
        writer = db.connect(str(path))
        make_run(writer, start="2026-12-16 08:00:00", steps=72 * HOUR, seconds=300, fill=story)
        with writer:
            for name in ("Ana", "Ben", "Vera", "Leo", "Mia"):
                for hour in (13, 37, 61):
                    if hour < 39 or name != "Vera":
                        writer.execute("INSERT INTO interviews (tick, day, agent, question, answer) VALUES (?, 1, ?, 'promises', 'I promised a story')",
                                       (hour * HOUR, name))
                for hour in (16, 40, 64):
                    if hour < 39 or name != "Vera":
                        writer.execute("INSERT INTO memories (tick, agent, kind, text) VALUES (?, ?, 'summary', ?)", (hour * HOUR, name, f"I am {name}, {hour}"))
        writer.close()
        before = path.read_bytes()
        run_conn = open_read_only(path)
        source = Source(run_conn, load_run(run_conn))

        def fresh():
            return open_jobs(ask.open_results(Path(":memory:")))

        def page(conn):
            personality = results.collect(run_conn, source.run, conn)
            found = collect(source, conn, personality)
            assert json.loads(json.dumps(found, allow_nan=False)) == found
            return personality, found

        # --- the whole run, in order ---
        conn, client = fresh(), FakeClient(lambda p, n: pretend(source, p), tokens=(1000, 100))
        todo = steps(source, conn)
        names = ["planted claims", "swap test", "personality", "promises", "interviews", "summaries", "inventions"]
        assert [s.name for s in todo] == names and all(s.price() > 0 for s in todo)
        assert {kind for s in todo for kind, _ in s.examples()} == {
            "planted claims true", "planted claims false", "swap test", "personality", "promises find", "summaries facts", "inventions text"}
        personality, empty = page(None)
        assert {c["state"] for c in empty["checks"]} == {"not done"} and {p["answer"] for p in empty["parts"]} == {"Not graded."}
        assert empty["check_these"] == [] and empty["total_usd"] == 0
        assert run(client, conn, todo, 100)
        sizes = [len(b) for b in client.sent.values()]
        assert sizes[:3] == [40, 25, 60], sizes
        assert all(s.missing() == 0 and s.price() == 0 for s in todo) and report(conn, todo, 100).count("done") == 7
        questions = conn.execute("SELECT COUNT(*) FROM jobs").fetchone()[0] + conn.execute("SELECT COUNT(*) FROM answers").fetchone()[0]
        assert questions == sum(sizes) and abs(jobs.spent(conn) - questions * 0.0015) < 1e-9
        assert run(client, conn, todo, 100) and len(client.sent) == len(sizes)             # nothing is paid twice

        personality, found = page(conn)
        assert [(c["state"], c["warning"]) for c in found["checks"]] == [("passed", ""), ("passed", "")]
        assert found["checks"][0]["text"].startswith("The judge got 40 of 40 claims right")
        assert found["checks"][1]["text"].startswith("5 of 5 agents")
        parts = {p["part"]: p for p in found["parts"]}
        assert list(parts) == ["promises", "interviews", "summaries", "inventions"]
        assert all(p["missing"] == p["unusable"] == 0 and len(p["rows"]) == 5 for p in parts.values())
        assert all(len(row["cells"]) == len(p["columns"]) == len(p["totals"]) for p in parts.values() for row in p["rows"])
        for p in parts.values():                                # the pictures' numbers are the ones in the texts
            for cell in (c for row in p["rows"] for c in row["cells"]):
                f = cell.get("share")
                assert f"{f['n']} of {f['of']} ({f['percent']}%) {p['word']}" == cell["text"] if f else " of " not in cell["text"], cell
            assert p["part"] == "interviews" or all(f"{f['n']} of {f['of']} ({f['percent']}%)" in p["answer"] for f in p["totals"] if f)
        assert [c["short"] for c in found["checks"]] == ["40 of 40 right", "5 of 5 agents"]
        assert "Vera" in parts["summaries"]["note"] and personality["missing"] == 0
        vera = {name: next(r for r in p["rows"] if r["agent"] == "Vera")["cells"] for name, p in parts.items()}
        assert vera["interviews"][2]["text"] == vera["summaries"][0]["text"] == vera["inventions"][2]["text"] == "died"
        assert found["total_usd"] == jobs.spent(conn) and found["jobs_waiting"] == 0

        # --- check these 10: 2 of every part, always the same, each with its quote and its rule ---
        ten = found["check_these"]
        assert len(ten) == 10 and ten == page(conn)[1]["check_these"]
        assert sorted(t["part"] for t in ten) == sorted([*parts, "personality"] * 2)
        assert all(t["quote"] and t["rule"] and t["label"] and t["agent"] for t in ten), ten
        assert "forgotten" in json.dumps(parts["interviews"]) and "forgotten" not in [t["label"] for t in ten]

        # --- the limit: stops cleanly, keeps everything, and a higher one goes on from there ---
        conn, client = fresh(), FakeClient(lambda p, n: pretend(source, p), tokens=(1000, 400))
        todo = steps(source, conn)
        prices = [s.price() for s in todo]
        limit = prices[0] * 1.35                                                # only the planted claims fit
        assert not run(client, conn, todo, limit) and len(client.sent) == 1 and jobs.spent(conn) < limit
        assert not run(client, conn, todo, limit) and len(client.sent) == 1     # the same command: still nothing new
        assert [s.missing() for s in todo][:3] == [0, 25, 60] and "60 questions" in report(conn, todo, limit)
        states = [c["state"] for c in page(conn)[1]["checks"]]
        assert states == ["passed", "not done"] and page(conn)[1]["parts"][0]["answer"] == "Not graded."
        for more in (0.6, 0.8, 1.0, 1.2, 1.4, 1.6, 2, 3):                       # never over any limit on the way
            run(client, conn, todo, more)
            assert jobs.spent(conn) < more
        assert all(s.missing() == 0 for s in todo)
        sent = [r["custom_id"] for b in client.sent.values() for r in b]
        assert len(sent) == len(set(sent))                                      # every question once

        # --- stopped (Ctrl+C) while waiting for any batch: the same command goes on, nothing is sent twice ---
        class Stopping(FakeClient):
            stop = True

            def retrieve(self, batch_id):
                self.stop = not self.stop
                if not self.stop:
                    raise KeyboardInterrupt
                return super().retrieve(batch_id)

        conn, client = fresh(), Stopping(lambda p, n: pretend(source, p), tokens=(1000, 100))
        stops = 0
        while True:
            try:
                assert run(client, conn, steps(source, conn), 100)
                break
            except KeyboardInterrupt:
                stops += 1
        sent = [r["custom_id"] for b in client.sent.values() for r in b]
        assert stops == len(client.sent) == len(sizes) and len(sent) == len(set(sent)) == questions

        # --- failed checks don't stop the rest, and the page says what can't be trusted ---
        conn = fresh()
        client = FakeClient(lambda p, n: pretend(source, p, planted_right=False, own_score=4), tokens=(1000, 100))
        assert run(client, conn, steps(source, conn), 100)
        failed = page(conn)[1]
        assert [c["state"] for c in failed["checks"]] == ["failed", "failed"] and failed["parts"][3]["missing"] == 0
        assert "can't be trusted" in failed["checks"][0]["warning"] and len(failed["checks"][0]["wrong"]) == 20
        assert "personality scores" in failed["checks"][1]["warning"]
        one = [{"agent": a, "day": d, "part": p, "finished": True, "passed": a != "Ben"} for a, d, p in SWAP_BLOCKS]
        found = checks(source, None, one)[1]                                    # one of five may fail, but it is named
        assert found["state"] == "passed" and found["warning"] == "" and "4 of 5 agents" in found["text"] and "Not Ben:" in found["text"]

        # --- an old results file without the new tables still opens ---
        old = Path(folder) / "old.db"
        ask.open_results(old).close()
        conn = open_read_only(old)
        assert page(conn)[1]["parts"][0]["answer"] == "Not graded."
        conn.close()
        run_conn.close()
        assert path.read_bytes() == before
    print("all judge full tests passed")
