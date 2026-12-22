from dataclasses import dataclass, field
from sim import settings
from sim.resources import Storage
from sim.action import Action

def clamp(value: float) -> float:
    return max(settings.NEED_MIN, min(settings.NEED_MAX, value))


@dataclass
class Agent:
    name: str
    age: int
    place: str = settings.START_PLACE
    hunger: float = settings.HUNGER_START
    energy: float = settings.ENERGY_START
    social: float = settings.SOCIAL_START
    asleep: bool = False
    carrying: Storage = field(default_factory=lambda: Storage(capacity=settings.CARRY_MAX))
    current: Action | None = None   # None = doing nothing
    dead: bool = False
    starving: int = 0               # seconds starving so far
    progress: int = 0               # seconds done so far
    duration: int = 0               # seconds needed in total
    talk_lines: int = 0             # lines said during the current (or last) talk

    def update(self, seconds: int, fire_burning: bool = True) -> None: 
        if self.dead:
            return      
        if (self.asleep):
            self.hunger += seconds / settings.HUNGER_SECONDS_ASLEEP
            if (fire_burning == False):
                rate = settings.ENERGY_PER_HOUR_SLEEP_COLD
            else: 
                rate = settings.ENERGY_PER_HOUR_SLEEP
            self.energy += seconds / 3600 * rate            
        else:
            self.hunger += seconds / settings.HUNGER_SECONDS_AWAKE
            self.energy -= seconds / settings.ENERGY_SECONDS_AWAKE
            self.social -= seconds / settings.SOCIAL_SECONDS_ALONE
        # starving counts the same way asleep or awake
        if self.hunger >= settings.NEED_MAX:
            self.starving += seconds
        else:
            self.starving = 0
        self.hunger = clamp(self.hunger)
        self.social = clamp(self.social)
        self.energy = clamp(self.energy)
    
    def eat(self, item: str) -> None: 
        self.hunger -= settings.FOOD_VALUE[item]
        self.hunger = clamp(self.hunger)
    
    def talked(self) -> None: 
        self.social += settings.SOCIAL_PER_TALK
        self.social = clamp(self.social)


if __name__ == "__main__":
    HOUR = 60 * 60

    # --- Creating the family ---
    agents = [Agent(name, age) for name, age in settings.FAMILY]
    for agent in agents:
        print(agent)
    assert len(agents) == 5
    mia = agents[4]
    assert mia.name == "Mia" and mia.age == 6
    assert mia.place == "house"
    assert mia.hunger == settings.HUNGER_START and mia.energy == 8 and mia.social == 7

    # --- Awake for 4 hours ---
    # expected hunger: start + time / seconds per +1, never above NEED_MAX
    hunger_after_4h = min(settings.NEED_MAX,
                          settings.HUNGER_START + 4 * HOUR / settings.HUNGER_SECONDS_AWAKE)
    ben = Agent("Ben", 42)
    ben.update(4 * HOUR)
    print("Ben after 4 h awake:", ben.hunger, ben.energy, ben.social)
    assert abs(ben.hunger - hunger_after_4h) < 1e-6
    assert ben.energy == 6        # 8 - 4/2
    assert ben.social == 5        # 7 - 4/2

    # --- Eating ---
    ben.eat("vegetables")
    food = settings.FOOD_VALUE["vegetables"]
    assert abs(ben.hunger - max(settings.NEED_MIN, hunger_after_4h - food)) < 1e-6
    ben.hunger = settings.NEED_MIN + food / 2   # less than the food takes away
    ben.eat("vegetables")
    assert ben.hunger == settings.NEED_MIN      # clamped, not below

    # --- Sleeping by a burning fire ---
    ana = Agent("Ana", 40)
    ana.asleep = True
    ana.energy = 2
    ana.update(2 * HOUR)          # fire_burning defaults to True
    print("Ana after 2 h sleep, fire on:", ana.energy)
    assert ana.energy == 6        # 2 + 2 h * 2
    expected = min(settings.NEED_MAX,
                   settings.HUNGER_START + 2 * HOUR / settings.HUNGER_SECONDS_ASLEEP)
    assert abs(ana.hunger - expected) < 1e-6
    assert ana.social == 7        # no change while asleep

    # --- Sleeping with the fire out ---
    vera = Agent("Vera", 68)
    vera.asleep = True
    vera.energy = 2
    vera.update(2 * HOUR, fire_burning=False)
    print("Vera after 2 h sleep, fire out:", vera.energy)
    assert vera.energy == 4       # 2 + 2 h * 1

    # --- Energy can't go above 10 ---
    vera.update(10 * HOUR)
    assert vera.energy == 10

    # --- Social can't go above 10 ---
    leo = Agent("Leo", 15)
    for _ in range(10):
        leo.talked()
    assert leo.social == 10

    # --- Awake in 30 s ticks gives the same result as one big step ---
    leo2 = Agent("Leo", 15)
    for _ in range(480):          # 480 x 30 s = 4 h
        leo2.update(30)
    assert abs(leo2.hunger - hunger_after_4h) < 1e-6

    # --- Carrying limit ---
    assert leo.carrying.add("wood", 8) == 8
    assert leo.carrying.add("berries", 5) == 2
    assert leo.carrying.total() == 10
    assert ben.carrying.total() == 0  # every agent has its own hands
    
        # --- A new agent is doing nothing ---
    assert ben.current is None and ben.progress == 0

    # --- Starving: grows at maximum hunger, resets after eating ---
    sam = Agent("Sam", 30)
    sam.hunger = settings.NEED_MAX
    sam.update(30)
    sam.update(30)
    assert sam.starving == 60
    sam.eat("berries")
    sam.update(30)
    assert sam.hunger < settings.NEED_MAX and sam.starving == 0

    # --- Starving counts while asleep too ---
    sam.hunger = settings.NEED_MAX
    sam.asleep = True
    sam.update(30)
    sam.update(30)
    assert sam.starving == 60

    print("all agent tests passed")