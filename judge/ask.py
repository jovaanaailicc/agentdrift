"""Sends the questions as one batch (half price) and saves the answers in a separate file:
runs/judge/<run>.db. The batch's id is saved first, so if the program stops while it waits, the
same command continues and nothing is paid twice."""
import hashlib
import json
import sqlite3
import time
from dataclasses import dataclass
from pathlib import Path

from judge.blocks import Block
from judge.rules import check, question

MODEL = "claude-sonnet-5-6"
PRICE_INPUT, PRICE_OUTPUT = 1.0, 5.0        # $ per million tokens: Sonnet 5.6 at the batch price
MAX_TOKENS = 16000                          # the thinking counts too
REPEATS = 3                                 # every block is graded this many times
ROUNDS = 2                                  # an answer with a problem is asked once more
WAIT_SECONDS = 30


@dataclass
class Item:
    block: Block
    text_of: str          # whose personality text
    personality: str
    swap: bool            # True = the swap test
    repeat: int

    @property
    def arguments(self) -> dict:
        return question(self.block, self.personality, self.text_of, self.swap)

    @property
    def id(self) -> str:
        """The same question always has the same id; a changed rule or text gives a new one."""
        asked = json.dumps([MODEL, self.arguments, self.repeat], sort_keys=True)
        return hashlib.sha256(asked.encode()).hexdigest()[:32]


def open_results(path: Path) -> sqlite3.Connection:
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS batches (id TEXT PRIMARY KEY, round INTEGER, done INTEGER DEFAULT 0);
        CREATE TABLE IF NOT EXISTS answers (
            item TEXT, round INTEGER, block TEXT, text_of TEXT, swap INTEGER, repeat INTEGER, model TEXT,
            stop_reason TEXT, answer TEXT, problems TEXT, cost_usd REAL, PRIMARY KEY (item, round));""")
    return conn


def estimate(items: list[Item]) -> float:
    """Roughly, in $: about 3.5 characters per token, and about 4000 tokens for each answer."""
    characters = sum(len(json.dumps(i.arguments)) for i in items)
    return (characters / 3.5 * PRICE_INPUT + len(items) * 4000 * PRICE_OUTPUT) / 1_000_000


def best(conn: sqlite3.Connection, item: Item) -> tuple[dict | None, list[str]] | None:
    """The item's usable answer with the fewest problems; None if it wasn't asked yet."""
    rows = conn.execute("SELECT answer, stop_reason FROM answers WHERE item = ? ORDER BY round", (item.id,)).fetchall()
    if not rows:
        return None
    checked = [check(a, item.block, item.text_of) if stop == "end_turn" else (None, [f"stopped: {stop}"])
               for a, stop in rows]
    return min(checked, key=lambda c: (c[0] is None, len(c[1])))


def missing(conn: sqlite3.Connection, items: list[Item]) -> list[tuple[Item, int]]:
    """What still has to be asked, with its round."""
    result = []
    for item in items:
        rounds = conn.execute("SELECT COUNT(*) FROM answers WHERE item = ?", (item.id,)).fetchone()[0]
        answer = best(conn, item)
        if rounds < ROUNDS and (answer is None or answer[1]):
            result.append((item, rounds + 1))
    return result


def send(client, conn: sqlite3.Connection, asked: list[tuple[Item, int]]) -> None:
    round_ = asked[0][1]
    batch = client.messages.batches.create(requests=[
        {"custom_id": item.id, "params": {"model": MODEL, "max_tokens": MAX_TOKENS, **item.arguments}}
        for item, _ in asked])
    with conn:
        conn.execute("INSERT INTO batches (id, round) VALUES (?, ?)", (batch.id, round_))
    print(f"Sent {len(asked)} questions. Batch {batch.id}")


def collect(client, conn: sqlite3.Connection, items: list[Item]) -> None:
    """Wait for every batch that isn't saved yet and save its answers."""
    known = {item.id: item for item in items}
    for batch_id, round_ in conn.execute("SELECT id, round FROM batches WHERE done = 0").fetchall():
        while (batch := client.messages.batches.retrieve(batch_id)).processing_status != "ended":
            print(f"  waiting: {batch.request_counts.processing} left (Ctrl+C is safe, run the command again later)")
            time.sleep(WAIT_SECONDS)
        failed = []
        with conn:
            for r in client.messages.batches.results(batch_id):
                if r.result.type != "succeeded":            # not billed, so nothing to save: it can be asked again
                    failed.append(str(getattr(r.result, "error", r.result.type)))
                    continue
                message, item = r.result.message, known.get(r.custom_id)
                text = next((b.text for b in reversed(message.content) if b.type == "text"), "")
                cost = (message.usage.input_tokens * PRICE_INPUT + message.usage.output_tokens * PRICE_OUTPUT) / 1e6
                problems = check(text, item.block, item.text_of)[1] if item else []
                conn.execute("INSERT OR REPLACE INTO answers VALUES (?,?,?,?,?,?,?,?,?,?,?)", (
                    r.custom_id, round_, item and item.block.key, item and item.text_of, item and item.swap,
                    item and item.repeat, message.model, message.stop_reason, text, json.dumps(problems), cost))
            conn.execute("UPDATE batches SET done = 1 WHERE id = ?", (batch_id,))
        if failed:
            raise SystemExit(f"{len(failed)} questions failed and weren't billed. The first error: {failed[0]}")


def run(client, conn: sqlite3.Connection, items: list[Item], agree) -> bool:
    """Ask everything that is missing. agree(number, dollars) is called before each batch; False stops."""
    collect(client, conn, items)
    while asked := missing(conn, items):
        round_ = min(r for _, r in asked)
        asked = [a for a in asked if a[1] == round_]
        if not agree(len(asked), estimate([i for i, _ in asked])):
            return False
        send(client, conn, asked)
        collect(client, conn, items)
    return True
