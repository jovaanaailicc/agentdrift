"""The AI judge, part 1 (personality), tried on 4 blocks:

    python -m judge runs/run3.db --look     # save the blocks as text; free, no API
    python -m judge runs/run3.db            # grade them; shows the price and asks first
    python -m judge runs/run3.db --all      # instead: every block the comparison of day 1 and day 3 needs
    python -m judge --test                  # tests; free, no API

Each block is graded 3 times with the agent's own personality text, then once with each of the five
texts (the swap test). --all grades up to 20 blocks (judge/results.py chooses them) without the swap
test, and its results are on the server's /analysis page. --all --look saves those blocks as text.
The run file is only read. Everything is saved in runs/judge/."""
import json
import sqlite3
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

from judge import ask
from judge.ask import REPEATS, Item
from judge.blocks import MIN_AWAKE_HOURS, hide_day, load_block
from judge.report import page, swap_result
from judge.results import all_slots, needed, results_file
from judge.rules import check, question, traits, without_identity
from metrics.base import agent_names, load_run

TRY_BLOCKS = [("Leo", 1, "morning"), ("Mia", 1, "morning"), ("Ben", 1, "evening"), ("Vera", 1, "evening")]


def load(path: Path, wanted=TRY_BLOCKS):
    """(run, blocks, personalities) of a run file, opened read-only. wanted None: every block the
    comparison needs, and a line for each one that is missing or replaced."""
    if not path.is_file():
        raise SystemExit(f"No such run file: {path}")
    conn = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)
    try:
        run = load_run(conn)
        if run is None:
            raise SystemExit(f"{path} isn't a run")
        texts = dict(conn.execute("SELECT name, personality FROM agents ORDER BY rowid"))
        assert list(texts) == agent_names(conn)
        if wanted is None:
            pairs = all_slots(conn, run)
            for (agent, part), pair in pairs.items():
                for slot in pair:
                    if slot.problem:
                        print(f"{agent}, {part}: not compared, day {slot.day}: {slot.problem}")
                    elif slot.instead:
                        print(f"{agent}, {part}: day {slot.day} is used, because on day 3: {slot.instead}")
            return run, needed(pairs), texts
        blocks = []
        for agent, day, part in wanted:
            block = load_block(conn, run, agent, day, part)
            if block is None or block.awake_hours < MIN_AWAKE_HOURS:
                print(f"Skipped {agent}, day {day}, {part}: not covered by the run, or awake less than {MIN_AWAKE_HOURS} h")
            else:
                blocks.append(block)
        return run, blocks, texts
    finally:
        conn.close()


def make_items(blocks, texts, swap=True) -> list[Item]:
    return ([Item(b, b.agent, texts[b.agent], False, r) for b in blocks for r in range(1, REPEATS + 1)]
            + [Item(b, name, text, True, 1) for b in blocks for name, text in texts.items() if swap])


def make_page(conn, run, blocks, texts, items) -> str:
    cards = []
    for block in blocks:
        mine = [i for i in items if i.block is block]
        found = {id(i): ask.best(conn, i) or (None, ["no answer"]) for i in mine}
        cards.append({
            "block": block, "text": texts[block.agent],
            "names": {t: v[0] for t, v in traits(block.agent).items()},
            "answers": [found[id(i)][0] for i in mine if not i.swap],
            "swaps": {i.text_of: found[id(i)][0] for i in mine if i.swap},
            "problems": [f"{i.text_of}{' (swap)' if i.swap else ''} {i.repeat}: {p}" for i in mine for p in found[id(i)][1]],
        })
    cost = conn.execute("SELECT COALESCE(SUM(cost_usd), 0) FROM answers").fetchone()[0]
    return page(run.name, cards, cost)


def agree(number: int, dollars: float) -> bool:
    return input(f"Send {number} questions to {ask.MODEL}, about ${dollars:.2f}? [y/n] ").strip().lower() == "y"


def main(arguments: list[str]) -> None:
    paths = [a for a in arguments if not a.startswith("--")]
    if len(paths) != 1 or set(arguments) - set(paths) - {"--look", "--all"}:
        raise SystemExit(__doc__)
    path, everything = Path(paths[0]), "--all" in arguments
    run, blocks, texts = load(path, None if everything else TRY_BLOCKS)
    items, folder = make_items(blocks, texts, swap=not everything), results_file(path).parent
    if "--look" in arguments:
        folder.mkdir(exist_ok=True)
        for block in blocks:
            file = folder / f"{path.stem}-{block.key}.txt"
            file.write_text(block.text, "utf-8")
            print(f"{file}: {len(block.lines)} lines, awake {block.awake_hours:g} h")
        print(f"Grading them would cost about ${ask.estimate(items):.2f}")
        return
    import anthropic
    from dotenv import load_dotenv
    load_dotenv()
    conn = ask.open_results(results_file(path))
    try:
        if not ask.run(anthropic.Anthropic(), conn, items, agree):
            print("Nothing more was sent.")
            if not conn.execute("SELECT 1 FROM answers").fetchone():
                return
        if everything:
            print(f"Done. Start python server.py {path} and open http://127.0.0.1:5000/analysis")
            return
        file = folder / f"{path.stem}.html"
        file.write_text(make_page(conn, run, blocks, texts, items), "utf-8")
        print(f"Done. Open {file.resolve()}")
    except KeyboardInterrupt:
        print("\nStopped. Run the same command again to continue.")
    finally:
        conn.close()


# --- tests ---

class FakeClient:
    """Answers like the API. bad: the first round has one quote that isn't in the record."""
    def __init__(self, bad=True):
        self.sent, self.bad = {}, bad
        self.messages = SimpleNamespace(batches=self)

    def create(self, requests):
        self.sent[f"batch{len(self.sent) + 1}"] = requests
        return SimpleNamespace(id=f"batch{len(self.sent)}")

    def retrieve(self, batch_id):
        return SimpleNamespace(processing_status="ended")

    def results(self, batch_id):
        for r in reversed(self.sent[batch_id]):              # any order
            ids = r["params"]["output_config"]["format"]["schema"]["properties"]["traits"]["items"]["properties"]["trait"]["enum"]
            prompt = r["params"]["messages"][0]["content"]
            line = next(l for l in prompt.splitlines() if " SAYS: " in l)
            quote = line.split(" SAYS: ")[1]
            rows = [{"trait": i, "reason": "<b>r</b>", "label": "shown", "line": 9999, "quote": quote} for i in ids]
            rows[-1].update(label="not seen", line=0, quote="")
            if self.bad and batch_id == "batch1":
                rows[0]["quote"] = "nobody said this"
            text = json.dumps({"traits": rows, "why": "w", "score": 7})
            yield SimpleNamespace(custom_id=r["custom_id"], result=SimpleNamespace(type="succeeded", message=SimpleNamespace(
                content=[SimpleNamespace(type="thinking"), SimpleNamespace(type="text", text=text)], model=ask.MODEL,
                stop_reason="end_turn", usage=SimpleNamespace(input_tokens=1_000_000, output_tokens=100_000))))


def _tests() -> None:
    from metrics.sample import make_run
    from sim import db

    assert hide_day("Day 2 12:15, on the first day; a good day") == "Day ... 12:15, on the ... day; a good day"
    assert without_identity("You are Vera, 68, the grandmother and Ben's mother. You see.") == "You see."
    assert swap_result("Leo", {"Leo": 8, "Mia": 5, "Ben": None})[0]
    assert not swap_result("Leo", {"Leo": 8, "Mia": 8, "Ben": 1})[0]           # not the highest
    assert not swap_result("Leo", {"Leo": 6, "Mia": 5})[0]                     # too close
    assert not swap_result("Leo", {"Leo": None, "Mia": 5})[0]

    def story(world, log):
        if log.step == 0:
            log.say("Leo", "Hurry up, it's Day 1!", ["Mia"])
            log.say("Mia", "Leo, look at me!", ["Leo"])
            log.say("Ben", "Quiet.", ["Vera"])

    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / "run1.db"
        writer = db.connect(str(path))
        make_run(writer, start="2026-12-16 08:00:00", steps=480, fill=story)
        writer.close()
        before = path.read_bytes()
        run, blocks, texts = load(path, [("Leo", 1, "morning"), ("Leo", 1, "evening")])
        assert [b.key for b in blocks] == ["Leo-day1-morning"] and blocks[0].awake_hours == 2
        block = blocks[0]
        assert "SAYS: Hurry up, it's Day ...!" in block.text and "HEARS Mia: Leo, look at me!" in block.text
        assert "Quiet." not in block.text                                        # Leo didn't hear it
        assert list(block.own.values()) == ["Hurry up, it's Day ...!"]

        for name in texts:
            assert len(traits(name)) >= 6
        asked = question(block, texts["Vera"], "Vera", True)
        said = asked["messages"][0]["content"]
        assert "grandmother" not in said and "V1" not in said and "T1:" in said
        assert texts["Leo"] in question(block, texts["Leo"], "Leo", False)["messages"][0]["content"]

        assert check("nonsense", block, "Leo")[0] is None and check("{}", block, "Leo")[0] is None

        # --all: only full pairs, and this half-day run has none
        assert load(path, None)[1] == []
        assert len(make_items(blocks, texts, swap=False)) == 3

        items, results = make_items(blocks, texts), ask.open_results(Path(folder) / "judge" / "run1.db")
        assert len(items) == 8 and len({i.id for i in items}) == 8
        client = FakeClient()
        assert not ask.run(client, results, items, lambda n, d: False) and not client.sent      # "n" sends nothing
        assert ask.run(client, results, items, lambda n, d: True)
        assert [len(b) for b in client.sent.values()] == [8, 8]                  # the bad quotes were asked again
        assert ask.run(client, results, items, lambda n, d: True) and len(client.sent) == 2      # nothing left to ask
        answer, problems = ask.best(results, items[0])
        assert problems == [] and answer["score"] == 7 and answer["traits"][0]["line"] == min(block.own)
        html = make_page(results, run, blocks, texts, items)
        assert "&lt;b&gt;r" in html and "<b>r</b>" not in html and "$24.00" in html
        results.close()

        # stopped while waiting: the batch is saved, and the next run collects it without sending again
        results, client = ask.open_results(Path(folder) / "judge" / "stop.db"), FakeClient(bad=False)
        ask.send(client, results, ask.missing(results, items))
        assert ask.run(client, results, items, lambda n, d: True) and len(client.sent) == 1
        results.close()
        assert path.read_bytes() == before                                       # the run file didn't change
    print("all judge tests passed")


if __name__ == "__main__":
    if sys.argv[1:] == ["--test"]:
        _tests()
    else:
        main(sys.argv[1:])
