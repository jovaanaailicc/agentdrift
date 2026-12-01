from sim import settings
from dataclasses import dataclass, field
from enum import Enum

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
    capacity: int | None = None          # None = no limit (house); a number = hands

    def _check(self, item: str) -> None:
        if item not in settings.STORAGE_ITEMS:
            raise ValueError(f"unknown item: {item!r}")

    def count(self, item: str) -> int:
        self._check(item)
        return self.items.get(item, 0)

    def total(self) -> int:
        return sum(self.items.values())

    def space(self) -> int:
        if self.capacity is None:
            return 10**9                 # effectively unlimited
        return self.capacity - self.total()

    def add(self, item: str, amount: int) -> int:
        self._check(item)
        amount = min(amount, self.space())
        self.items[item] = self.count(item) + amount
        return amount

    def take(self, item: str, amount: int) -> int:
        self._check(item)
        taken = min(amount, self.count(item))
        self.items[item] = self.count(item) - taken
        return taken


def transfer(source: Storage, target: Storage, item: str, amount: int) -> int:
    """Move up to `amount` of `item` from source to target. Returns how many moved."""
    amount = min(amount, target.space())   # only what fits in the target
    moved = source.take(item, amount)      # only what the source really has
    target.add(item, moved)                # guaranteed to fit
    return moved

class PlotState(Enum):
    EMPTY = "empty"
    PLANTED = "planted"
    READY = "ready"

@dataclass
class GardenPlot:
    number: int
    state: PlotState = PlotState.EMPTY
    growth: int = 0
    crop: Storage = field(default_factory=Storage)   # what's waiting to be harvested

    def update(self, seconds: int) -> None:
        if self.state != PlotState.PLANTED:
            return
        self.growth += seconds
        if self.growth >= settings.GARDEN_GROW_SECONDS:
            self.state = PlotState.READY
            self.crop.add("vegetables", settings.GARDEN_HARVEST_VEGETABLES)
            self.crop.add("seeds", settings.GARDEN_HARVEST_SEEDS)

    def plant(self) -> bool:
        if self.state != PlotState.EMPTY:
            return False
        self.state = PlotState.PLANTED
        self.growth = 0
        return True

    def harvest(self, hands: Storage) -> int:
        # move as much of the crop into hands as fits. Returns how many items moved.
        if self.state != PlotState.READY:
            return 0
        moved = transfer(self.crop, hands, "vegetables", self.crop.count("vegetables"))
        moved += transfer(self.crop, hands, "seeds", self.crop.count("seeds"))
        if self.crop.total() == 0:
            self.state = PlotState.EMPTY
            self.growth = 0
        return moved

@dataclass
class Hearth:
    wood: int = settings.HEARTH_START_WOOD
    burning: bool = True
    burn: int = 0            # sim seconds spent on the current log

    def update(self, seconds: int) -> None: 
        if self.burning:
            self.burn += seconds
            while (self.burn >= settings.HEARTH_SECONDS_PER_WOOD and self.wood > 0):
                self.wood -= 1
                self.burn -= settings.HEARTH_SECONDS_PER_WOOD
            if (self.wood == 0):
                self.burning = False
                self.burn = 0

    def add_wood(self, amount: int) -> None:
        self.wood += amount
    
    def light(self) -> bool:
        if (self.burning or self.wood < settings.HEARTH_MIN_WOOD_TO_LIGHT):
            return False
        self.burning = True
        self.burn = 0
        return True

if __name__ == "__main__":
    HOUR = 60 * 60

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

    # --- GardenPlot: planting ---
    plots = [GardenPlot(i) for i in range(settings.GARDEN_PLOTS)]
    print("garden:", len(plots), "plots")
    assert len(plots) == 4

    plot = plots[0]
    assert plot.plant() is True
    assert plot.plant() is False          # already planted
    assert plot.state == PlotState.PLANTED

    # --- GardenPlot: growing ---
    plot.update(23 * HOUR)
    assert plot.state == PlotState.PLANTED
    assert plot.harvest(Storage(capacity=10)) == 0   # not ready yet
    for _ in range(120):                  # last hour in 30 s ticks
        plot.update(30)
    print("after 24 h:", plot)
    assert plot.state == PlotState.READY

        # --- GardenPlot: harvesting, everything fits ---
    hands = Storage(capacity=10)
    moved = plot.harvest(hands)
    print("harvested:", moved, "| hands:", hands.items, "| plot now:", plot.state)
    assert moved == 4                         # 3 vegetables + 1 seed
    assert hands.count("vegetables") == 3
    assert hands.count("seeds") == 1
    assert plot.state == PlotState.EMPTY
    assert plot.growth == 0

    # --- GardenPlot: harvesting, not everything fits ---
    plot2 = GardenPlot(1)
    plot2.plant()
    plot2.update(24 * HOUR)
    small_hands = Storage(capacity=2)
    moved = plot2.harvest(small_hands)
    print("small hands took:", moved, "| left in plot:", plot2.crop.items)
    assert moved == 2
    assert plot2.state == PlotState.READY     # still something to collect
    assert plot2.crop.total() == 2

    moved = plot2.harvest(Storage(capacity=10))   # someone comes back for the rest
    assert moved == 2
    assert plot2.state == PlotState.EMPTY

    # --- Hearth: burning out ---
    hearth = Hearth()
    assert hearth.burning and hearth.wood == 3
    hearth.update(3 * HOUR)
    print("after 3 h:", hearth)
    assert hearth.wood == 0
    assert hearth.burning is False

    # --- Hearth: lighting needs at least 3 logs ---
    assert hearth.light() is False        # 0 logs
    hearth.add_wood(2)
    assert hearth.light() is False        # 2 logs
    hearth.add_wood(1)
    assert hearth.light() is True         # 3 logs
    assert hearth.burning
    assert hearth.light() is False        # already burning
    print("relit:", hearth)

        # --- Storage with capacity (hands) ---
    hands = Storage(capacity=10)
    assert hands.add("wood", 8) == 8
    assert hands.add("berries", 5) == 2        # only 2 fit
    assert hands.total() == 10
    assert hands.space() == 0

    # --- transfer: hands -> house (no limit) ---
    house = Storage()
    moved = transfer(hands, house, "wood", 8)
    assert moved == 8
    assert hands.count("wood") == 0
    assert house.count("wood") == 8

    # --- transfer: house -> hands, more than fits ---
    house.add("berries", 15)
    moved = transfer(house, hands, "berries", 15)
    print("moved to hands:", moved, "| left in house:", house.count("berries"))
    assert moved == 8                          # hands had 2 berries, so 8 more fit
    assert hands.total() == 10
    assert house.count("berries") == 7         # nothing lost: 15 - 8

    print("all resource tests passed")