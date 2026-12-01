from dataclasses import dataclass


@dataclass
class Action:
    name: str                  # "pick", "go", "eat", "talk", ...
    target: str | None = None  # a place, an item, or another agent's name
    amount: int = 1


if __name__ == "__main__":
    go = Action("go", target="forest")
    eat = Action("eat", target="berries")
    add_wood = Action("add_wood", amount=3)
    print(go, eat, add_wood, sep="\n")
    assert go.amount == 1
    assert add_wood.target is None
    print("action tests passed")