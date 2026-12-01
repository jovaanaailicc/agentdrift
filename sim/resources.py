from sim import settings
from dataclasses import dataclass, field

@dataclass

class Bush:
    place: str
    berries: int = settings.BUSH_START_BERRIES
    growth: int = 0

    @property
    def is_full(self) -> bool:
        return self.berries >= settings.BUSH_MAX_BERRIES

    def update(self, seconds: int) -> None:
        if self.is_full:
            self.growth = 0
            return
        self.growth += seconds 
        while (self.growth >= settings.BUSH_SECONDS_PER_BERRY):
            self.berries += 1
            self.growth -= settings.BUSH_SECONDS_PER_BERRY

    def pick(self, amount: int) -> int:
        pick = min(amount, self.berries)
        self.berries -= pick
        return pick



@dataclass
class Storage: 
    items: dict[str, int] = field(default_factory=dict)

    def _check(self, item: str) -> None:
        if item not in settings.STORAGE_ITEMS:
            raise ValueError(f"unknown item: {item!r}")

    def count(self, item: str) -> int:
        self._check(item)
        return self.items.get(item, 0)

    def add(self, item: str, amount: int) -> None:
        self._check(item)
        self.items[item] = self.count(item) + amount

    def take(self, item: str, amount: int) -> int:
        self._check(item)
        taken = min(self.items.get(item), amount)
        self.items[item] = self.count(item) - taken
        return taken
    

if __name__ == "__main__":
    # --- Bush: growth ---
    bush = Bush("north_bush", berries=0)
    for _ in range(600):          # 600 ticks x 30 s = 5 sim hours
        bush.update(30)
    print("after 5 h:", bush)
    assert bush.berries == 5

    # --- Bush: picking more than there is ---
    picked = bush.pick(10)
    print("picked:", picked, "| left:", bush.berries)
    assert picked == 5
    assert bush.berries == 0

    # --- Bush: a full bush stays full and saves no growth ---
    full = Bush("east_bush", berries=12)
    for _ in range(360):          # 3 more sim hours
        full.update(30)
    print("full bush:", full)
    assert full.berries == 12
    assert full.growth == 0
    assert full.is_full

    # --- Storage ---
    storage = Storage()
    storage.add("wood", 3)
    taken = storage.take("wood", 5)
    print("taken wood:", taken, "| left:", storage.count("wood"))
    assert taken == 3
    assert storage.count("wood") == 0

    try:
        storage.add("wod", 1)
    except ValueError as error:
        print("typo caught:", error)
    else:
        raise AssertionError("add('wod', 1) should have raised ValueError")

    print("all resource tests passed")  
                


    