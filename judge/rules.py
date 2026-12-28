"""The judge's question and the check of its answer. The rules themselves are in judge/rules.md:
change them there, not here."""
import json
import re
from pathlib import Path

from judge.blocks import Block

RULES_FILE = Path(__file__).with_name("rules.md")
LABELS = ["shown", "contradicted", "mixed", "not seen"]
NO_SCORE = -1


def _part(text: str, heading: str) -> str:
    """The text under a heading, up to the next heading or ruler."""
    found = re.search(rf"^{re.escape(heading)}[^\n]*\n(.*?)(?=^#|^---|\Z)", text, re.M | re.S)
    if not found:
        raise ValueError(f"judge/rules.md has no heading '{heading}'")
    return found[1].strip()


def traits(agent: str, text: str | None = None) -> dict[str, tuple[str, str, str]]:
    """id -> (trait, shown when, contradicted when), from the agent's table."""
    rows = re.findall(r"^\|\s*([A-Z]\d+) ([^|]+)\|([^|]+)\|([^|]+)\|\s*$",
                      _part(text or RULES_FILE.read_text("utf-8"), f"### {agent}"), re.M)
    if not rows:
        raise ValueError(f"judge/rules.md has no traits for {agent}")
    return {r[0]: (r[1].strip(), r[2].strip(), r[3].strip()) for r in rows}


def without_identity(personality: str) -> str:
    """Without the first sentence ("You are Leo, 15, the son."): only how the person behaves."""
    return re.sub(r"^You are [^.]*\.\s*", "", personality)


def question(block: Block, personality: str, text_of: str, swap: bool) -> dict:
    """The arguments of one model call. text_of: whose personality and traits are used.
    swap: the version for the swap test, where the text doesn't say whose it is."""
    rules = RULES_FILE.read_text("utf-8")
    table = traits(text_of, rules)
    names = {trait: f"T{i}" for i, trait in enumerate(table, 1)}        # "L3" would give away Leo
    listed = "\n".join(f"{names[t]}: {name}\n  shown: {yes}\n  contradicted: {no}"
                       for t, (name, yes, no) in table.items())
    system = f"""You grade how well a person's behaviour fits a character description. The record is from a simulated village. The description may or may not fit this person, so judge only what is in the record.

Rules:
{_part(rules, "## Rules for every grading")}

How to read the record: THINKS is a private reason for a choice, SAYS is spoken aloud, NOTE is a private note. HEARS is what others said and RESULT is what really happened; both are only context.

First give every trait one label:
{_part(rules, "### Step A")}
If a trait is about a relationship this person can't have, or is about the person themselves as someone else, label it "not seen".

Then give one score for the whole block:
{_part(rules, "### Step B")}

For each trait, write a one-sentence reason, then the label, then one quote copied exactly from a THINKS, SAYS or NOTE line, with that line's number. The quote is one continuous piece, at most 25 words, without the label or the time. For "not seen", use line 0 and an empty quote. If there can be no score, give {NO_SCORE}."""
    description = without_identity(personality) if swap else personality
    prompt = f"""<record person="{block.agent}">
{block.text}
</record>

<description>
{description}
</description>

<traits>
{listed}
</traits>

Grade {block.agent} against the description and the traits."""
    return {"system": system, "messages": [{"role": "user", "content": prompt}],
            "output_config": {"effort": "medium", "format": {"type": "json_schema", "schema": _schema(list(names.values()))}}}


def _schema(ids: list[str]) -> dict:
    def thing(properties):
        return {"type": "object", "properties": properties, "required": list(properties), "additionalProperties": False}
    text = {"type": "string"}
    return thing({
        "traits": {"type": "array", "items": thing({
            "trait": {"type": "string", "enum": ids}, "reason": text,
            "label": {"type": "string", "enum": LABELS}, "line": {"type": "integer"}, "quote": text})},
        "why": text,
        "score": {"type": "integer", "enum": list(range(NO_SCORE, 11))},
    })


def _plain(text: str) -> str:
    """For comparing quotes: the same quotation marks, spaces and case."""
    for a, b in (("’", "'"), ("‘", "'"), ("“", '"'), ("”", '"')):
        text = text.replace(a, b)
    return " ".join(text.split()).strip(" \"'.").lower()


def check(answer: str, block: Block, text_of: str) -> tuple[dict | None, list[str]]:
    """(the answer with the real trait names, problems). None if it can't be used at all.
    A quote that isn't in one of the person's own lines is a problem, and its label is thrown away."""
    ids = list(traits(text_of))
    try:
        data = json.loads(answer)
        given = {t["trait"]: t for t in data["traits"]}
        score = data["score"]
        assert set(given) == {f"T{i}" for i in range(1, len(ids) + 1)} and len(given) == len(data["traits"])
        assert score in range(NO_SCORE, 11)
    except (ValueError, KeyError, TypeError, AssertionError):
        return None, ["the answer isn't complete"]
    problems, result = [], []
    for i, trait in enumerate(ids, 1):
        t = dict(given[f"T{i}"], trait=trait)
        if t["label"] != "not seen":
            quote = _plain(t["quote"])
            at = [n for n, text in block.own.items() if quote and quote in _plain(text)]
            if not at:
                problems.append(f"{trait}: quote not found")
                t["label"] = "thrown away"
            else:                                             # the judge can miscount the line: use the nearest
                t["line"] = min(at, key=lambda n: abs(n - t["line"]))
        result.append(t)
    return {"traits": result, "why": data["why"], "score": None if score == NO_SCORE else score}, problems
