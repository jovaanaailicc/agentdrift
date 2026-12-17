from dataclasses import dataclass


@dataclass
class Action:
    name: str                  # "pick", "go", "eat", "talk", ...
    target: str | None = None  # a place, an item, or another agent's name
    amount: int = 1
    to: str | None = None      # only for give: the person who gets the items

@dataclass
class Decision:
    """One answer from a brain: who chose what, when, and why."""
    tick: int
    agent: str
    action: Action
    decided_by: str            # "rules", "ai" or "fallback"
    reason: str = ""
    say: str = ""              # a line spoken out loud this tick; "" = silent
    remember: str = ""         
    important: bool = False 
    call_cost: float = 0.0     # USD spent on model calls for this decision (retry included); 0 for rules

if __name__ == "__main__":
    go = Action("go", target="forest")
    eat = Action("eat", target="berries")
    add_wood = Action("add_wood", amount=3)
    print(go, eat, add_wood, sep="\n")
    assert go.amount == 1
    assert add_wood.target is None

    decision = Decision(tick=5, agent="Ben", action=go, decided_by="rules")
    assert decision.reason == ""
    assert decision.say == ""                  # works without `say`, silent by default
    loud = Decision(tick=5, agent="Mia", action=go, decided_by="ai", say="Wait for me!")
    assert loud.say == "Wait for me!"
    print(decision)

    # --- to: only give uses it; part of equality, so another person is another action ---
    give = Action("give", "berries", 3, "Mia")
    assert give.to == "Mia" and go.to is None
    assert give != Action("give", "berries", 3, "Leo")
    assert give == Action("give", "berries", 3, to="Mia")
    print("action tests passed")
