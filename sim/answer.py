"""Wrapps the model's text into a valid answer, or "invalid" with the reason. No API involved.

Lenient about the wrapping, strict about the content. Inside that, every field must have the right type."""

import json
from dataclasses import dataclass

from sim.action import Action
from sim.actions import CONTINUE, RULES

INVALID = "invalid"
TRUNCATED = "truncated"      # the model hit max_tokens and the answer was cut off


@dataclass
class Answer:
    action: Action | None = None
    say: str = ""
    reason: str = ""
    remember: str = ""
    important: bool = False
    error: str | None = None         # None means valid
    error_kind: str | None = None    # "invalid" or "truncated"; None when valid


def failed(error: str, stop_reason: str | None) -> Answer:
    # An answer that couldn't be read. Cut off by max_tokens = "truncated", otherwise "invalid".
    kind = TRUNCATED if stop_reason == "max_tokens" else INVALID
    return Answer(error=error, error_kind=kind)


def find_json(text: str) -> str | None:
    # Everything from the first { to the last }, or None if there is no such pair.
    start = text.find("{")
    end = text.rfind("}")
    if start == -1 or end < start:
        return None
    return text[start:end + 1]


def parse_answer(text: str, stop_reason: str | None) -> Answer:
    """The model's text -> Answer. Check `answer.error` before using anything else."""
    # 1. find the JSON
    found = find_json(text)
    if found is None:
        return failed("no JSON object found", stop_reason)

    # 2. read it; it must be an object ({...}), not a list, string or number
    try:
        data = json.loads(found)
    except json.JSONDecodeError as error:
        return failed(f"not valid JSON: {error.msg}", stop_reason)
    if not isinstance(data, dict):
        return failed("the answer must be a JSON object", stop_reason)

    # 3. the action: a known name ("continue" or one of RULES)
    name = data.get("action")
    if name is None:
        return failed("missing action", stop_reason)
    if type(name) is not str:
        return failed("action must be a string", stop_reason)
    if name != CONTINUE and name not in RULES:
        return failed(f"unknown action: {name}", stop_reason)

    # 4. the types of the other fields; missing is fine, unknown fields are ignored.
    # null counts as "not given": models often write null for a field they don't need,
    # e.g. {"action": "rest", "target": null}. A formatting habit, not a wrong answer.
    for field in ("target", "amount", "say", "reason", "remember"):
        if field in data and data[field] is None:
            del data[field]
    # `type(x) is int` and not isinstance(x, int): in Python True is also an int.
    target = data.get("target")
    if "target" in data and type(target) is not str:
        return failed("target must be a string", stop_reason)
    amount = data.get("amount", 1)
    if type(amount) is not int:
        return failed("amount must be a whole number", stop_reason)
    for field in ("say", "reason", "remember"):
        if field in data and type(data[field]) is not str:
            return failed(f"{field} must be a string", stop_reason)
    important = data.get("important", False)
    if type(important) is not bool:
        return failed("important must be true or false", stop_reason)
    # `to` belongs only to give. For every other action it is ignored, whatever it holds: otherwise
    # the same choice could differ from the action in progress by `to` alone and cancel it.
    # For give, missing or null is a valid answer; check_give then says who is missing.
    to = None
    if name == "give":
        to = data.get("to")
        if to is not None and type(to) is not str:
            return failed("to must be a string", stop_reason)

    return Answer(
        action=Action(name, target, amount, to),
        say=data.get("say", ""),
        reason=data.get("reason", ""),
        remember=data.get("remember", ""),
        important=important,
    )


if __name__ == "__main__":

    def ok(text: str) -> Answer:
        answer = parse_answer(text, "end_turn")
        assert answer.error is None and answer.error_kind is None, answer
        return answer

    def bad(text: str, stop_reason: str = "end_turn") -> Answer:
        answer = parse_answer(text, stop_reason)
        assert answer.error is not None and answer.action is None, answer
        return answer

    # --- a full, valid answer ---
    answer = ok('{"action": "store", "target": "berries", "amount": 5, "say": "Food for later.", '
                '"reason": "Hands are full.", "remember": "Storage had 4 berries.", "important": true}')
    print(answer)
    assert answer.action == Action("store", "berries", 5)
    assert answer.say == "Food for later." and answer.reason == "Hands are full."
    assert answer.remember == "Storage had 4 berries." and answer.important is True

    # --- missing fields get their defaults ---
    answer = ok('{"action": "continue"}')
    assert answer == Answer(action=Action("continue", None, 1))
    assert ok('{"action": "chop"}').action == Action("chop")

    # --- lenient wrapping: whitespace, a code fence, text around the JSON ---
    expected = Action("go", "forest")
    assert ok('  \n {"action": "go", "target": "forest"} \n ').action == expected
    assert ok('```json\n{"action": "go", "target": "forest"}\n```').action == expected
    assert ok('I am cold.\n{"action": "go", "target": "forest"}\nThat is all.').action == expected
    assert ok('{"action": "talk", "target": "Ben", "say": "Hi {Ben}!"}').action == Action("talk", "Ben")

    # --- no JSON at all ---
    assert bad("pick").error == "no JSON object found"
    assert bad("").error == "no JSON object found"
    assert bad("} backwards {").error == "no JSON object found"
    assert bad("pick").error_kind == "invalid"

    # --- cut off by max_tokens: truncated, not invalid ---
    cut = '{"action": "go", "target": "for'
    assert bad(cut, "max_tokens").error_kind == "truncated"
    assert bad(cut, "end_turn").error_kind == "invalid"     # same text, not cut off: invalid
    assert bad('{"action": "talk", "say": "a {b} c', "max_tokens").error_kind == "truncated"  # a } got in

    # --- broken JSON, or not an object ---
    assert bad("{action: go}").error.startswith("not valid JSON")
    assert bad('{"action": "go",}').error.startswith("not valid JSON")
    assert bad('"pick"').error == "no JSON object found"
    # first { to last } takes the object out of a list: read as that object
    assert ok('[{"action": "pick"}]').action == Action("pick")
    # ...but two objects are not one answer
    assert bad('{"action": "pick"} {"action": "rest"}').error.startswith("not valid JSON")

    # --- the action ---
    assert bad('{"target": "forest"}').error == "missing action"
    assert bad('{"action": "fly"}').error == "unknown action: fly"
    assert bad('{"action": 3}').error == "action must be a string"
    assert bad('{"action": "Pick"}').error == "unknown action: Pick"   # names are exact
    # possible or not is check()'s job, not the parser's:
    assert ok('{"action": "light", "target": "the moon"}').action == Action("light", "the moon")

    # --- wrong types ---
    assert bad('{"action": "go", "target": 5}').error == "target must be a string"
    assert bad('{"action": "store", "target": "wood", "amount": "5"}').error == "amount must be a whole number"
    assert bad('{"action": "store", "target": "wood", "amount": 2.5}').error == "amount must be a whole number"
    assert bad('{"action": "store", "target": "wood", "amount": true}').error == "amount must be a whole number"
    assert bad('{"action": "rest", "say": 42}').error == "say must be a string"
    assert bad('{"action": "rest", "reason": ["tired"]}').error == "reason must be a string"
    assert bad('{"action": "rest", "remember": {"x": 1}}').error == "remember must be a string"
    assert bad('{"action": "rest", "important": "yes"}').error == "important must be true or false"
    assert bad('{"action": "rest", "important": 1}').error == "important must be true or false"

    # --- null means "not given": same as a missing field ---
    answer = ok('{"action": "rest", "target": null, "amount": null, "say": null, '
                '"reason": null, "remember": null}')
    assert answer == Answer(action=Action("rest", None, 1))          # amount defaults to 1
    assert ok('{"action": "go", "target": null}').action == Action("go", None, 1)
    # ...but only for those fields: a null action or important is still wrong
    assert bad('{"action": null}').error == "missing action"
    assert bad('{"action": "rest", "important": null}').error == "important must be true or false"

    # --- a negative amount passes the parser; the world rule refuses it later ---
    assert ok('{"action": "store", "target": "berries", "amount": -5}').action.amount == -5

    # --- extra unknown fields are ignored ---
    assert ok('{"action": "rest", "mood": "grumpy", "thoughts": [1, 2]}').action == Action("rest")

    # --- a whole JSON object that fits doesn't count as truncated ---
    assert ok('{"action": "rest"}').error_kind is None
    assert parse_answer('{"action": "rest"}', "max_tokens").error is None

    # --- to: read only for give ---
    give = ok('{"action": "give", "target": "berries", "amount": 3, "to": "Mia"}')
    assert give.action == Action("give", "berries", 3, "Mia")
    assert ok('{"action": "give", "target": "berries"}').action == Action("give", "berries", 1, None)  # missing
    assert ok('{"action": "give", "target": "wood", "to": null}').action.to is None                     # null
    assert bad('{"action": "give", "target": "wood", "to": 5}').error == "to must be a string"
    assert bad('{"action": "give", "target": "wood", "to": ["Mia"]}').error == "to must be a string"
    assert bad('{"action": "give", "to": true}').error_kind == "invalid"
    # ...ignored with every other action, whatever is in it: the action stays the same
    assert ok('{"action": "rest", "to": "Mia"}').action == Action("rest")
    assert ok('{"action": "store", "target": "wood", "amount": 2, "to": 5}').action == Action("store", "wood", 2)
    assert ok('{"action": "talk", "to": {"x": 1}}').action.to is None
    assert ok('{"action": "continue", "to": "Ben"}').action == Action("continue")

    print("all answer tests passed")
