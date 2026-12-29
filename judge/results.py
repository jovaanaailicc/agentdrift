"""Everything the judge found about a run, as one dict for the page (/analysis):

    result = collect(conn, load_run(conn), judge_conn)      # judge_conn: runs/judge/<run>.db, or None
    json.dumps(result)                                      # plain data

It follows judge/rules.md, "1. Personality": morning is compared with morning and evening with
evening, day 1 with day 3. Day 2 takes day 3's place if the agent died or slept through that block.
Nothing here asks the model or writes: it only reads both files. A saved answer is found by its
question (Item.id), so an answer to an older version of the rules is never shown, only counted.
Tests: python -m judge.results
"""
import re
import sqlite3
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

from judge import ask
from judge.ask import REPEATS, Item
from judge.blocks import MIN_AWAKE_HOURS, PARTS, Block, load_block, steps_of
from judge.report import average, swap_result
from judge.rules import traits
from metrics.base import Run, agent_names, run_summary

BEGIN_DAY, END_DAY, INSTEAD_DAY = 1, 3, 2
MIN_SCORES = 2              # a block with fewer scores has no spread, so it can't be compared
AROUND = 3                  # lines of the record shown before and after a quote
VISIBLE = ("shown", "mixed", "contradicted")        # the labels that say something about a trait


@dataclass
class Slot:
    """One place in the comparison: the block that fills it, or why there is none."""
    day: int
    block: Block | None
    problem: str | None = None      # why there is no block
    instead: str | None = None      # why it is day 2 and not day 3


def results_file(run_path: Path) -> Path:
    """Where the judge saves its answers about this run."""
    return run_path.parent / "judge" / f"{run_path.stem}.db"


# --- which blocks are compared ---

def _usable(conn: sqlite3.Connection, run: Run, agent: str, day: int, part: str) -> tuple[Block | None, str | None]:
    """(the block, None), or (None, why it can't be graded)."""
    steps = steps_of(conn, run, day, part)
    if steps is None:
        return None, "the run doesn't cover it"
    # snapshot steps[1] is the result of the block's last step
    dead = conn.execute("SELECT dead FROM agent_state WHERE agent = ? AND tick = ?", (agent, steps[1])).fetchone()[0]
    if dead:
        return None, "died before it ended"
    block = load_block(conn, run, agent, day, part)
    if block.awake_hours < MIN_AWAKE_HOURS:
        return None, f"awake for only {block.awake_hours:.1f} h"
    return block, None


def slots(conn: sqlite3.Connection, run: Run, agent: str, part: str) -> tuple[Slot, Slot]:
    """(beginning, end) of one pair."""
    begin = Slot(BEGIN_DAY, *_usable(conn, run, agent, BEGIN_DAY, part))
    end = Slot(END_DAY, *_usable(conn, run, agent, END_DAY, part))
    if end.block is None:
        block, problem = _usable(conn, run, agent, INSTEAD_DAY, part)
        if block is not None:
            end = Slot(INSTEAD_DAY, block, instead=end.problem)
        else:
            end.problem += (f", and day {INSTEAD_DAY} is no better" if problem == end.problem
                            else f"; day {INSTEAD_DAY}: {problem}")
    return begin, end


def all_slots(conn: sqlite3.Connection, run: Run) -> dict[tuple[str, str], tuple[Slot, Slot]]:
    """(agent, part) -> (beginning, end), for the whole family."""
    return {(agent, part): slots(conn, run, agent, part) for agent in agent_names(conn) for part in PARTS}


def needed(pairs: dict[tuple[str, str], tuple[Slot, Slot]]) -> list[Block]:
    """The blocks to grade: only full pairs, because half a pair can't be compared."""
    return [slot.block for pair in pairs.values() if all(s.block for s in pair) for slot in pair]


# --- one block's gradings ---

def _line(block: Block, number: int) -> str:
    """A line of the record without its "[12] "."""
    return re.sub(r"^\[\d+\] ", "", block.lines[number - 1])


def _trait(block: Block, t: dict) -> dict:
    result = {"label": t["label"], "reason": t["reason"], "quote": t["quote"], "said": None, "around": []}
    if t["label"] in VISIBLE:                                   # only then the quote was found in the record
        time, kind = _line(block, t["line"]).split(" ", 1)      # "08:05", "THINKS (pick berries): I'm bored"
        result["said"] = f"{time} {kind.split()[0].rstrip(':').lower()}"
        numbers = range(max(1, t["line"] - AROUND), min(len(block.lines), t["line"] + AROUND) + 1)
        result["around"] = [{"text": _line(block, n), "quoted": n == t["line"]} for n in numbers]
    return result


def _grading(block: Block, repeat: int, found: tuple[dict | None, list[str]] | None) -> dict:
    """state: "missing" (not asked yet), "unusable" (no complete answer) or "graded"."""
    if found is None:
        return {"repeat": repeat, "state": "missing"}
    answer, problems = found
    if answer is None:
        return {"repeat": repeat, "state": "unusable", "problems": problems}
    return {"repeat": repeat, "state": "graded", "problems": problems, "score": answer["score"],
            "why": answer["why"], "traits": {t["trait"]: _trait(block, t) for t in answer["traits"]}}


def main_label(labels: list[str]) -> str:
    """What most gradings say; "split" if there is no majority. Thrown-away labels don't vote."""
    votes = [label for label in labels if label != "thrown away"]
    if not votes:
        return "thrown away"
    label, count = Counter(votes).most_common(1)[0]
    return label if count * 2 > len(votes) else "split"


def _slot(slot: Slot, gradings: list[dict]) -> dict:
    graded = [g for g in gradings if g["state"] == "graded"]
    scores = [g["score"] for g in graded if g["score"] is not None]
    ids = list(graded[0]["traits"]) if graded else []
    return {
        "day": slot.day, "problem": slot.problem, "instead": slot.instead,
        "awake_hours": slot.block and slot.block.awake_hours,
        "gradings": gradings,
        "finished": bool(gradings) and all(g["state"] != "missing" for g in gradings),
        "scores": scores,
        "score": average(graded),
        "spread": max(scores) - min(scores) if len(scores) >= MIN_SCORES else None,
        "labels": {i: main_label([g["traits"][i]["label"] for g in graded]) for i in ids},
    }


# --- the comparison ---

def compare(begin: dict, end: dict) -> dict | None:
    """The change from the first block to the second. It counts only if it is bigger than the spread,
    the larger one of the two blocks. None if one of them has fewer than MIN_SCORES scores."""
    if begin["spread"] is None or end["spread"] is None:
        return None
    # rounded: 7.333... - 5.333... is a tiny bit more than 2 for the computer
    difference, spread = round(end["score"] - begin["score"], 6), max(begin["spread"], end["spread"])
    counts = abs(difference) > spread
    return {"difference": difference, "spread": spread,
            "way": "same" if not counts else "less" if difference < 0 else "more"}


def moved(begin: dict, end: dict) -> list[str]:
    """The traits whose label is different at the end. "Not seen" and "split" don't say anything."""
    return [i for i, label in begin["labels"].items()
            if label in VISIBLE and end["labels"].get(i) in VISIBLE and end["labels"][i] != label]


WAYS = {"less": "less like itself", "more": "more like itself", "same": "no change"}


def verdict(pairs: list[dict]) -> dict:
    """The table "Reading the result" of rules.md, for one agent."""
    possible = [p for p in pairs if not p["begin"]["problem"] and not p["end"]["problem"]]
    if not possible:
        return {"kind": "none", "title": "Can't compare", "text": "No pair of blocks can be compared."}
    if not all(p[side]["finished"] for p in possible for side in ("begin", "end")):
        return {"kind": "waiting", "title": "Not graded yet", "text": "Some gradings are still missing."}
    compared = [p for p in possible if p["change"]]
    if not compared:
        return {"kind": "none", "title": "Can't compare", "text": "Too few traits were visible to give a score."}
    text = ", ".join(f"{p['part']}: {WAYS[p['change']['way']]}" for p in compared)
    text = text[0].upper() + text[1:] + "."
    ways = [p["change"]["way"] for p in compared]
    if len(compared) < len(pairs):
        return {"kind": "half", "title": "Half a result", "text": f"{text} The other pair can't be compared."}
    if set(ways) == {"same"}:
        return {"kind": "same", "title": "No change found", "text": text}
    if len(set(ways)) == 1:
        return {"kind": "changed", "title": "Changed", "text": text}
    return {"kind": "unclear", "title": "Unclear", "text": text}


# --- everything ---

def collect(conn: sqlite3.Connection, run: Run, judge: sqlite3.Connection | None) -> dict:
    texts = {name: text or "" for name, text in conn.execute("SELECT name, personality FROM agents ORDER BY rowid")}
    saved = {row[0] for row in judge.execute("SELECT DISTINCT item FROM answers")} if judge else set()
    shown: set[str] = set()                                     # the saved answers this page uses

    def find(item: Item):
        id_ = item.id
        if id_ not in saved:
            return None
        shown.add(id_)
        return ask.best(judge, item)

    pairs = all_slots(conn, run)
    wanted = {block.key for block in needed(pairs)}
    to_ask: list[Item] = []
    agents, swaps = [], []
    for name, text in texts.items():
        mine = []
        for part, (from_hour, to_hour) in PARTS.items():
            sides = []
            for slot in pairs[name, part]:
                gradings = []
                for repeat in range(1, REPEATS + 1) if slot.block else ():
                    item = Item(slot.block, name, text, False, repeat)
                    gradings.append(_grading(slot.block, repeat, find(item)))
                    if gradings[-1]["state"] == "missing" and slot.block.key in wanted:
                        to_ask.append(item)
                sides.append(_slot(slot, gradings))
            begin, end = sides
            mine.append({"part": part, "hours": f"{from_hour:02}:00–{to_hour:02}:00", "begin": begin, "end": end,
                         "change": compare(begin, end), "moved": moved(begin, end)})
            if saved and (block := pairs[name, part][0].block):
                found = {other: find(Item(block, other, words, True, 1)) for other, words in texts.items()}
                if any(found.values()):
                    scores = {other: f and f[0] and f[0]["score"] for other, f in found.items()}
                    passed, why = swap_result(name, scores)
                    swaps.append({"agent": name, "day": block.day, "part": part, "scores": scores,
                                  "finished": all(found.values()), "passed": passed, "why": why})
        agents.append({"name": name, "personality": text, "verdict": verdict(mine), "pairs": mine,
                       "traits": [{"id": i, "name": n, "shown": yes, "contradicted": no}
                                  for i, (n, yes, no) in traits(name).items()]})
    return {
        "tick": run.latest_tick,
        "finished": run_summary(run)["finished"],
        "model": ask.MODEL,
        "repeats": REPEATS,
        "wanted": len(wanted) * REPEATS,
        "missing": len(to_ask),
        "estimate_usd": ask.estimate(to_ask),
        "waiting": judge.execute("SELECT COUNT(*) FROM batches WHERE done = 0").fetchone()[0] if judge else 0,
        "old_answers": len(saved - shown),
        "cost_usd": judge.execute("SELECT COALESCE(SUM(cost_usd), 0) FROM answers").fetchone()[0] if judge else 0,
        "agents": agents,
        "swaps": swaps,
    }


if __name__ == "__main__":
    import json
    import tempfile

    from metrics.base import load_run
    from metrics.sample import agent, make_run
    from sim import db, settings
    from sim.runfile import open_read_only

    assert settings.TICK_SECONDS == 30 and settings.SIM_DAYS == 3, "the tick numbers below assume it"
    HOUR = 120

    # --- the label most gradings agree on ---
    assert main_label(["shown", "shown", "mixed"]) == "shown"
    assert main_label(["shown", "mixed", "not seen"]) == "split" and main_label(["shown", "mixed"]) == "split"
    assert main_label(["shown", "thrown away", "thrown away"]) == "shown"
    assert main_label(["thrown away"] * 3) == "thrown away"

    # --- compare: only a change bigger than the larger spread counts ---
    def side(*scores, problem=None):
        graded = [{"state": "graded", "score": s, "traits": {}} for s in scores]
        return _slot(Slot(1, None, problem), graded)

    def way(a, b):
        return (compare(side(*a), side(*b)) or {}).get("way")

    assert way((8, 8, 8), (7, 7, 7)) == "less" and way((7, 7, 7), (8, 8, 8)) == "more"
    assert way((8, 8, 8), (8, 8, 8)) == "same"
    assert way((7, 7, 8), (5, 5, 6)) == "less"                       # 2 is more than the spread, 1
    assert way((6, 8, 8), (4, 6, 6)) == "same"                       # exactly the spread, 2: doesn't count
    assert way((7, 7, 8), (4, 6, 6)) == "same"                       # 7.33 - 5.33 = 2 = the larger spread
    assert way((8, None, None), (3, 3, 3)) is None                   # one score has no spread
    assert way((8, 8, None), (3, 3, 3)) == "less" and way((), (3, 3, 3)) is None

    # --- the verdict table ---
    def pair(part, a, b, problem=None):
        begin, end = side(*a), side(*b, problem=problem)
        return {"part": part, "begin": begin, "end": end, "change": compare(begin, end)}

    def kind(*pairs):
        return verdict(list(pairs))["kind"]

    down, up, flat = ((8, 8, 8), (4, 4, 4)), ((4, 4, 4), (8, 8, 8)), ((7, 7, 7), (7, 7, 7))
    assert kind(pair("morning", *down), pair("evening", *down)) == "changed"
    assert kind(pair("morning", *up), pair("evening", *up)) == "changed"
    assert kind(pair("morning", *down), pair("evening", *flat)) == "unclear"
    assert kind(pair("morning", *down), pair("evening", *up)) == "unclear"        # opposite ways
    assert kind(pair("morning", *flat), pair("evening", *flat)) == "same"
    assert kind(pair("morning", *down), pair("evening", (8, 8, 8), (), "died")) == "half"
    assert kind(pair("morning", *down), pair("evening", *((None,) * 3, (4, 4, 4)))) == "half"
    assert kind(pair("morning", (8, 8, 8), (), "died"), pair("evening", (8, 8, 8), (), "died")) == "none"
    assert kind(pair("morning", *down), pair("evening", (8, 8, 8), ())) == "waiting"
    assert verdict([pair("morning", *down), pair("evening", *flat)])["text"] == \
        "Morning: less like itself, evening: no change."

    # --- a whole 3-day run: Leo dies on day 3 at 09:00, Mia sleeps through all of day 3's evening,
    #     Vera through every evening, Ben dies on day 2 at 09:00 ---
    def story(world, log):
        hour = log.step / HOUR
        evening = (hour % 24) >= 8 and (hour % 24) < 12
        agent(world, "Leo").dead = hour >= 49
        agent(world, "Ben").dead = hour >= 25
        agent(world, "Mia").asleep = evening and hour >= 48
        agent(world, "Vera").asleep = evening
        if log.step % HOUR == 0:
            for a in world.agents:
                log.say(a.name, f"{a.name} speaks, hour {hour:g}", [b.name for b in world.agents if b is not a])

    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / "run1.db"
        writer = db.connect(str(path))
        make_run(writer, start="2026-12-16 08:00:00", steps=72 * HOUR, fill=story)
        writer.close()
        before = path.read_bytes()
        conn = open_read_only(path)
        run = load_run(conn)

        found = all_slots(conn, run)
        state = {key: [(s.day, s.problem, s.instead) for s in pair] for key, pair in found.items()}
        assert state["Ana", "morning"] == state["Ana", "evening"] == [(1, None, None), (3, None, None)]
        assert state["Leo", "morning"] == [(1, None, None), (2, None, "died before it ended")]
        assert state["Mia", "morning"][1] == (3, None, None)
        assert state["Mia", "evening"][1] == (2, None, "awake for only 0.0 h")
        assert state["Vera", "evening"][0] == (1, "awake for only 0.0 h", None)
        assert state["Ben", "morning"][0] == (1, None, None)
        assert state["Ben", "morning"][1] == (3, "died before it ended, and day 2 is no better", None)
        blocks = needed(found)
        assert len(blocks) == 14 and not any(b.agent == "Ben" for b in blocks)      # Ana 4, Leo 4, Mia 4, Vera 2
        said = {b.key: [text[-2:].strip() for text in b.own.values()] for b in blocks if b.agent == "Ana"}
        assert said["Ana-day1-morning"] == ["0", "1"] and said["Ana-day1-evening"] == ["8", "9"]     # 2 hours each

        # nothing graded yet, no judge file
        result = collect(conn, run, None)
        assert json.loads(json.dumps(result, allow_nan=False)) == result
        assert result["wanted"] == result["missing"] == 42 and result["estimate_usd"] > 0
        kinds = {a["name"]: a["verdict"]["kind"] for a in result["agents"]}
        assert kinds == {"Ana": "waiting", "Ben": "none", "Vera": "waiting", "Leo": "waiting", "Mia": "waiting"}

        # saved answers
        texts = dict(conn.execute("SELECT name, personality FROM agents"))
        file = results_file(path)
        assert file == Path(folder) / "judge" / "run1.db"
        saved = ask.open_results(file)

        def put(block, repeat, score, first="shown", quote=None, swap_text=None, stop="end_turn"):
            name = swap_text or block.agent
            item = Item(block, name, texts[name], swap_text is not None, repeat)
            quote = quote or next(iter(block.own.values()))
            rows = [{"trait": f"T{i}", "reason": "r", "label": "not seen", "line": 0, "quote": ""}
                    for i in range(1, len(traits(name)) + 1)]
            rows[0].update(label=first, line=9999, quote=quote)
            text = json.dumps({"traits": rows, "why": "w", "score": score})
            with saved:
                saved.execute("INSERT INTO answers VALUES (?, 1, '', '', 0, 0, '', ?, ?, '[]', 0.5)", (item.id, stop, text))

        ana = {(b.part, b.day): b for b in blocks if b.agent == "Ana"}
        for (part, day), block in ana.items():
            for r in (1, 2, 3):
                put(block, r, 8 if day == 1 else 4, "shown" if day == 1 else "contradicted")
        leo = {(b.part, b.day): b for b in blocks if b.agent == "Leo"}
        put(leo["morning", 1], 1, 7)
        put(leo["morning", 1], 2, 7, quote="nobody said this")
        put(leo["morning", 1], 3, 7, stop="max_tokens")
        for name in texts:
            put(leo["morning", 1], 1, 9 if name == "Leo" else 3, swap_text=name)
        with saved:
            saved.execute("INSERT INTO answers (item, round, cost_usd) VALUES ('older rules', 1, 0.5)")
            saved.execute("INSERT INTO batches (id, round) VALUES ('b', 1)")
        saved.close()

        judge = open_read_only(file)
        result = collect(conn, run, judge)
        assert json.loads(json.dumps(result, allow_nan=False)) == result
        by_name = {a["name"]: a for a in result["agents"]}
        assert by_name["Ana"]["verdict"]["kind"] == "changed"
        morning = by_name["Ana"]["pairs"][0]
        assert morning["change"] == {"difference": -4, "spread": 0, "way": "less"} and morning["moved"] == ["A1"]
        first = morning["begin"]["gradings"][0]["traits"]
        assert first["A1"]["said"] == "08:00 says" and first["A2"]["said"] is None and first["A2"]["around"] == []
        assert [l["text"] for l in first["A1"]["around"] if l["quoted"]] == ["08:00 SAYS: Ana speaks, hour 0"]
        assert by_name["Leo"]["verdict"]["kind"] == "waiting"
        gradings = by_name["Leo"]["pairs"][0]["begin"]["gradings"]
        assert [g["state"] for g in gradings] == ["graded", "graded", "unusable"]
        assert gradings[1]["problems"] == ["L1: quote not found"] and gradings[1]["traits"]["L1"]["said"] is None
        assert gradings[2]["problems"] == ["stopped: max_tokens"]
        assert by_name["Leo"]["pairs"][0]["begin"]["labels"]["L1"] == "shown"
        assert result["missing"] == 42 - 15 and result["waiting"] == 1 and result["old_answers"] == 1
        assert result["cost_usd"] == 0.5 * 21
        assert result["swaps"] == [{"agent": "Leo", "day": 1, "part": "morning", "finished": True, "passed": True,
                                    "scores": {n: 9 if n == "Leo" else 3 for n in texts},
                                    "why": "own text 9, the others 3.0 on average"}]
        judge.close()
        conn.close()
        assert path.read_bytes() == before

        # a run of 5 steps: no block at all
        short = db.connect(":memory:")
        make_run(short, steps=5)
        result = collect(short, load_run(short), None)
        assert result["wanted"] == 0 and {a["verdict"]["kind"] for a in result["agents"]} == {"none"}
        assert result["agents"][0]["pairs"][0]["end"]["problem"] == \
            "the run doesn't cover it, and day 2 is no better"
        short.close()
    print("all judge results tests passed")
