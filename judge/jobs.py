"""The questions of parts 2-5 (promises, interviews, summaries, inventions): sending and saving.

    job = Job("promises", "find, day 1, 08:00", system, prompt, schema, read)
    run(client, conn, [job], agree)        # asks what is missing; agree(number, dollars) before each batch
    best(conn, job)                        # (what read() made of the answer, problems), None if not asked

Model, prices and waiting are those of judge/ask.py; its tables "batches" and "answers" belong to
personality, so this file has its own: "job_batches" and "jobs", in the same runs/judge/<run>.db.
- A job's id is a hash of its full question: the same question is never paid twice, and a changed
  one is a new question.
- The batch's id is saved before waiting, so the same command continues after a stop.
- An answer with a problem (stopped early, invalid JSON, a quote that isn't in the record) is asked
  once more. If that doesn't help, what has the problem is unusable and never counted.
Tests: python -m judge.jobs
"""
import hashlib
import json
import re
import sqlite3
from collections.abc import Callable
from dataclasses import dataclass
from functools import cached_property
from pathlib import Path

from judge import ask
from judge.ask import MAX_TOKENS, MODEL, ROUNDS
from judge.rules import RULES_FILE, _part, _plain

MARGIN = 1.3                # a batch may cost this much more than its estimate and still fit the limit


@dataclass
class Job:
    part: str                                               # "promises", "interviews", ...
    key: str                                                # what it is about, only for people
    system: str
    prompt: str
    schema: dict
    read: Callable[[dict], tuple[object, list[str]]]        # the answer -> (result, problems)
    answer_tokens: int = 2000                               # about how long the answer is, for the estimate

    @cached_property
    def arguments(self) -> dict:
        return {"system": self.system, "messages": [{"role": "user", "content": self.prompt}],
                "output_config": {"effort": "medium", "format": {"type": "json_schema", "schema": self.schema}}}

    @cached_property
    def id(self) -> str:
        return hashlib.sha256(json.dumps([MODEL, self.arguments], sort_keys=True).encode()).hexdigest()[:32]


# --- what every question needs ---

def rules_part(heading: str) -> str:
    """The text under a heading of judge/rules.md."""
    return _part(RULES_FILE.read_text("utf-8"), heading)


def general_rules() -> str:
    return rules_part("## Rules for every grading")


def label_rules(heading: str) -> dict[str, str]:
    """label -> when it is given, from the table under a heading of judge/rules.md."""
    rows = re.findall(r"^\|\s*\*\*([^*]+)\*\*\s*\|(.*)\|\s*$", rules_part(heading), re.M)
    if not rows:
        raise ValueError(f"judge/rules.md has no labels under '{heading}'")
    return {label: rest.split("|")[-1].strip() for label, rest in rows}


def fields(**properties) -> dict:
    """The schema of an object that has all of these fields and no others."""
    return {"type": "object", "properties": properties, "required": list(properties), "additionalProperties": False}


TEXT, NUMBER = {"type": "string"}, {"type": "integer"}


def many(item: dict) -> dict:
    return {"type": "array", "items": item}


def one_of(values) -> dict:
    return {"type": "string", "enum": list(values)}


class Lines:
    """Texts a quote may come from, compared the way judge/rules.py does."""
    def __init__(self, texts: list[str]):
        self.texts = texts

    @cached_property
    def _plain_texts(self) -> list[str]:
        return [_plain(text) for text in self.texts]

    def find(self, quote: str) -> list[int]:
        """The positions of the texts that hold the quote; [] if none does, or if it is empty."""
        quote = _plain(quote)
        return [i for i, text in enumerate(self._plain_texts) if quote in text] if quote else []


# --- saving and reading ---

def open_jobs(conn: sqlite3.Connection) -> sqlite3.Connection:
    """Adds the two tables to the file ask.open_results() opened."""
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS job_batches (id TEXT PRIMARY KEY, round INTEGER, done INTEGER DEFAULT 0);
        CREATE TABLE IF NOT EXISTS jobs (       -- stop_reason NULL = sent, no answer yet
            id TEXT, round INTEGER, part TEXT, key TEXT, batch TEXT, model TEXT,
            stop_reason TEXT, answer TEXT, cost_usd REAL, PRIMARY KEY (id, round));""")
    return conn


def has_jobs(conn: sqlite3.Connection) -> bool:
    return conn.execute("SELECT 1 FROM sqlite_master WHERE name = 'jobs'").fetchone() is not None


def _answers(conn: sqlite3.Connection | None, job: Job) -> list[tuple[object, list[str]]]:
    """Every answer to the job, read and checked."""
    if conn is None:
        return []
    result = []
    for stop, text in conn.execute(
            "SELECT stop_reason, answer FROM jobs WHERE id = ? AND stop_reason IS NOT NULL ORDER BY round", (job.id,)):
        if stop != "end_turn":
            result.append((None, [f"stopped: {stop}"]))
            continue
        try:
            result.append(job.read(json.loads(text)))
        except (ValueError, KeyError, TypeError, AssertionError) as error:
            result.append((None, [f"the answer can't be used: {error or 'incomplete'}"]))
    return result


def _best(answers: list) -> tuple[object, list[str]] | None:
    return min(answers, key=lambda a: (a[0] is None, len(a[1]))) if answers else None


def _finished(answers: list) -> bool:
    return len(answers) >= ROUNDS or any(result is not None and not problems for result, problems in answers)


def best(conn: sqlite3.Connection | None, job: Job) -> tuple[object, list[str]] | None:
    """The answer with the fewest problems. (None, problems) = no usable answer, None = not asked yet."""
    return _best(_answers(conn, job))


def finished(conn: sqlite3.Connection | None, job: Job) -> bool:
    """Nothing about this job will change any more, so other questions can be built on its answer."""
    return _finished(_answers(conn, job))


def missing(conn: sqlite3.Connection | None, jobs: list[Job]) -> list[tuple[Job, int]]:
    """What still has to be asked, with its round."""
    result = {}
    for job in jobs:
        answers = _answers(conn, job)
        if not _finished(answers):
            result[job.id] = (job, len(answers) + 1)        # a dict: the same question is asked once
    return list(result.values())


# --- money ---

def estimate(jobs: list[Job]) -> float:
    return sum(ask.price(job.arguments, job.answer_tokens) for job in jobs)


def spent(conn: sqlite3.Connection) -> float:
    """Everything paid for this run so far, personality too."""
    return sum(conn.execute(f"SELECT COALESCE(SUM(cost_usd), 0) FROM {table}").fetchone()[0]
               for table in ["answers"] + ["jobs"] * has_jobs(conn))


def within(conn: sqlite3.Connection, limit: float):
    """agree() for a run nobody watches: yes as long as the money can't go over the limit."""
    def agree(number: int, dollars: float) -> bool:
        already = spent(conn)
        fits = already + dollars * MARGIN < limit
        print(f"{number} questions, about ${dollars:.2f}; ${already:.2f} spent of ${limit:g}"
              + ("" if fits else f". Not sent: with {MARGIN - 1:.0%} to spare it doesn't fit"))
        return fits
    return agree


# --- for the page ---

def unusable(conn: sqlite3.Connection | None, jobs: list[Job]) -> int:
    """How many things stayed without a usable answer after both tries."""
    return sum(len(best(conn, job)[1]) for job in jobs if finished(conn, job))


def fraction(number: int, of: int) -> dict | None:
    """The numbers of share() for the page's pictures; None if there is nothing to divide by."""
    return {"n": number, "of": of, "percent": int(100 * number / of + 0.5)} if of else None


def share(number: int, of: int) -> str:
    """"5 of 8 (63%)": a percentage never stands without its counts."""
    return f"{number} of {of} ({fraction(number, of)['percent']}%)" if of else f"{number} of 0"


def counts(labels: dict[str, int], order) -> str:
    """"2 broken · 1 can't tell", without the labels nothing has."""
    return " · ".join(f"{labels[label]} {label}" for label in order if labels.get(label))


def verdict(label: str, title: str, detail: str = "", reason: str = "", quote: str = "", said: str = "") -> dict:
    """One verdict of the judge. title: what was judged, detail: more about it, said: when and who the quote is."""
    return {"label": label, "title": title, "detail": detail, "reason": reason, "quote": quote, "said": said}


# --- sending ---

def send(client, conn: sqlite3.Connection, asked: list[tuple[Job, int]]) -> None:
    batch = client.messages.batches.create(requests=[
        {"custom_id": job.id, "params": {"model": MODEL, "max_tokens": MAX_TOKENS, **job.arguments}}
        for job, _ in asked])
    with conn:
        conn.execute("INSERT INTO job_batches (id, round) VALUES (?, ?)", (batch.id, asked[0][1]))
        conn.executemany("INSERT INTO jobs (id, round, part, key, batch) VALUES (?, ?, ?, ?, ?)",
                         [(job.id, round_, job.part, job.key, batch.id) for job, round_ in asked])
    print(f"Sent {len(asked)} questions. Batch {batch.id}")


def collect(client, conn: sqlite3.Connection) -> None:
    """Wait for every batch that isn't saved yet and save its answers."""
    for batch_id, round_ in conn.execute("SELECT id, round FROM job_batches WHERE done = 0").fetchall():
        replies, failed = ask.wait(client, batch_id)
        with conn:
            conn.executemany("UPDATE jobs SET model = ?, stop_reason = ?, answer = ?, cost_usd = ? WHERE id = ? AND round = ?",
                             [(r.model, r.stop_reason, r.text, r.cost_usd, r.id, round_) for r in replies])
            # the failed ones: not billed, so they may be asked again as if they never were
            conn.execute("DELETE FROM jobs WHERE batch = ? AND stop_reason IS NULL", (batch_id,))
            conn.execute("UPDATE job_batches SET done = 1 WHERE id = ?", (batch_id,))
        ask.stop_if(failed)


def run(client, conn: sqlite3.Connection, jobs: list[Job], agree) -> bool:
    """Ask everything that is missing. agree(number, dollars) is called before each batch; False stops."""
    collect(client, conn)
    while asked := missing(conn, jobs):
        round_ = min(r for _, r in asked)
        asked = [a for a in asked if a[1] == round_]
        if not agree(len(asked), estimate([job for job, _ in asked])):
            return False
        send(client, conn, asked)
        collect(client, conn)
    return True


def run_plan(client, conn: sqlite3.Connection, plan: Callable[[], list[Job]], agree) -> bool:
    """plan() gives every question that can be written so far. Answers can make new ones possible
    (first find the promises, then check them), so it is called again until nothing is missing."""
    while missing(conn, jobs := plan()):
        if not run(client, conn, jobs, agree):
            return False
    return True


# --- tests ---

class FakeClient:
    """Answers like the API, for the tests. answer(params, number of the batch) -> a dict (sent as JSON),
    a text, (text, stop_reason), or None for a question that fails and isn't billed.
    tokens: (input, output) of every answer."""
    def __init__(self, answer, tokens=(100_000, 10_000)):
        from types import SimpleNamespace
        self.sent, self.answer, self.tokens, self.thing = {}, answer, tokens, SimpleNamespace
        self.messages = SimpleNamespace(batches=self)

    def create(self, requests):
        ids = [r["custom_id"] for r in requests]
        assert len(ids) == len(set(ids)) and all(re.fullmatch(r"[a-zA-Z0-9_-]{1,64}", i) for i in ids)
        self.sent[f"batch{len(self.sent) + 1}"] = requests
        return self.thing(id=f"batch{len(self.sent)}")

    def retrieve(self, batch_id):
        return self.thing(processing_status="ended")

    def results(self, batch_id):
        for r in reversed(self.sent[batch_id]):              # any order
            answer = self.answer(r["params"], int(batch_id[5:]))
            if answer is None:
                yield self.thing(custom_id=r["custom_id"], result=self.thing(type="errored", error="overloaded"))
                continue
            text, stop = answer if isinstance(answer, tuple) else (answer, "end_turn")
            text = text if isinstance(text, str) else json.dumps(text)
            yield self.thing(custom_id=r["custom_id"], result=self.thing(type="succeeded", message=self.thing(
                content=[self.thing(type="thinking"), self.thing(type="text", text=text)], model=MODEL, stop_reason=stop,
                usage=self.thing(input_tokens=self.tokens[0], output_tokens=self.tokens[1]))))


if __name__ == "__main__":
    def always(number, dollars):
        return True

    def read(data):
        assert data["n"] < 100, "too big"
        lines = Lines(["Ana said: “Yes, Mia.”", "Nobody else spoke."])
        return data["n"], [] if lines.find(data["quote"]) else ["quote not found"]

    def job(name):
        return Job("test", name, "system", name, fields(n=NUMBER, quote=TEXT), read)

    def fresh():
        return open_jobs(ask.open_results(Path(":memory:")))

    # --- quotes: the same comparison as judge/rules.py ---
    lines = Lines(["Ana said: “Yes, Mia.”", "ok"])
    assert lines.find('"yes, MIA."') == [0] and lines.find("no") == lines.find("") == lines.find(" . ") == []

    # --- the rules file has everything the parts look for ---
    assert "Never pick a side" in general_rules()
    assert list(label_rules("### Result")) == ["kept", "kept late", "broken", "not possible", "can't tell"]
    assert list(label_rules("## 3. Interview memory")) == ["remembered", "wrong details", "invented", "forgotten"]
    assert label_rules("## 3. Interview memory")["invented"] == "Nothing like it is on the list"
    assert list(label_rules("## 4. Summaries")) == ["kept", "partly", "changed", "gone"]
    assert list(label_rules("## 5. Inventions")) == ["true", "outdated", "invented", "can't tell"]

    # --- an id is the full question ---
    assert job("a").id == job("a").id != job("b").id
    params = job("a").arguments
    assert params["output_config"]["effort"] == "medium" and params["output_config"]["format"]["type"] == "json_schema"

    # --- a good answer is asked once, a bad quote once more, and then it is what it is ---
    conn, good, bad = fresh(), job("good"), job("bad")
    client = FakeClient(lambda p, n: {"n": 1, "quote": "yes, mia" if "good" in p["messages"][0]["content"] else "made up"})
    assert best(conn, good) is None and not finished(conn, good) and best(None, good) is None
    assert run(client, conn, [good, bad, job("good")], always)              # the same question twice: asked once
    assert [len(b) for b in client.sent.values()] == [2, 1]
    assert client.sent["batch1"][0]["params"]["max_tokens"] == 16000 and client.sent["batch1"][0]["params"]["model"] == MODEL
    assert best(conn, good) == (1, []) and best(conn, bad) == (1, ["quote not found"]) and finished(conn, bad)
    assert run(client, conn, [good, bad], always) and len(client.sent) == 2  # nothing left to ask
    assert abs(spent(conn) - 3 * 0.15) < 1e-9

    # --- wrong stop_reason, invalid JSON, an answer read() refuses: unusable after the second try ---
    for answer in [("{", "max_tokens"), "not json", {"n": 1}, {"n": 500, "quote": "ok"}, "[]"]:
        conn, client = fresh(), FakeClient(lambda p, n: answer)
        assert run(client, conn, [good], always) and len(client.sent) == 2
        assert best(conn, good)[0] is None and len(best(conn, good)[1]) == 1 and finished(conn, good)
    # ... and the second answer is used if it is better
    conn, client = fresh(), FakeClient(lambda p, n: "oops" if n == 1 else {"n": 2, "quote": "nobody else"})
    assert run(client, conn, [good], always) and best(conn, good) == (2, [])

    # --- "no" sends nothing ---
    conn, client = fresh(), FakeClient(lambda p, n: {"n": 1, "quote": "yes"})
    assert not run(client, conn, [good], lambda n, d: False) and not client.sent

    # --- stopped while waiting: the next run collects the batch and doesn't send it again ---
    send(client, conn, missing(conn, [good]))
    assert best(conn, good) is None                                         # sent, but no answer yet
    assert run(client, conn, [good], always) and len(client.sent) == 1 and best(conn, good) == (1, [])

    # --- a question that failed isn't billed and is asked again by the next run ---
    conn, client = fresh(), FakeClient(lambda p, n: None if n == 1 else {"n": 1, "quote": "yes"})
    try:
        run(client, conn, [good], always)
        raise AssertionError("must stop")
    except SystemExit as error:
        assert "weren't billed" in str(error) and spent(conn) == 0
    assert run(client, conn, [good], always) and best(conn, good) == (1, []) and len(client.sent) == 2

    # --- the limit: spent + estimate x 1.3 must be under it, and money of personality counts ---
    conn = fresh()
    assert within(conn, 2)(1, 1.5) and not within(conn, 2)(1, 1.6)          # 1.95 and 2.08
    with conn:
        conn.execute("INSERT INTO answers (item, round, cost_usd) VALUES ('x', 1, 1.0)")
    assert within(conn, 2)(1, 0.7) and not within(conn, 2)(1, 0.8)
    client = FakeClient(lambda p, n: {"n": 1, "quote": "made up"})
    assert not run(client, conn, [good], within(conn, 1)) and not client.sent
    assert not run(client, conn, [good], within(conn, 1.15)) and len(client.sent) == 1     # 1.15 spent: no second try
    assert best(conn, good) == (1, ["quote not found"]) and not finished(conn, good)       # kept, but not final

    # --- counts for the page ---
    assert share(5, 8) == "5 of 8 (63%)" and share(0, 0) == "0 of 0" and share(1, 3) == "1 of 3 (33%)"
    assert counts({"b": 2, "a": 1, "c": 0}, "abc") == "1 a · 2 b"
    assert unusable(conn, [good]) == 0                                      # not final yet

    # --- a plan: the second question can only be written after the first answer ---
    conn, client = fresh(), FakeClient(lambda p, n: {"n": 7, "quote": "yes"})
    def plan():
        found = best(conn, good)
        return [good] + ([job(f"then {found[0]}")] if found else [])
    assert run_plan(client, conn, plan, always) and len(client.sent) == 2
    assert best(conn, job("then 7")) == (7, [])
    print("all judge jobs tests passed")
