# Rule-based brain: a simple, temporary stand-in for the AI brain (step 4).

# Its only job is to keep the family alive well enough to test the world.
# Every agent follows the same rules, checked from top to bottom; the first rule that fits wins.

from sim import settings
from sim.action import Action
from sim.actions import CONTINUE, FOREST, GARDEN, HOUSE, first_plot
from sim.agent import Agent
from sim.resources import PlotState, Storage
from sim.world import World

HUNGRY = 6          # eat at this hunger or more
STARVING = 8        # wake up at this hunger or more
TIRED = 3           # go to sleep at this energy or less
RESTED = 9          # wake up (during the day) at this energy or more
LONELY = 4          # talk at this social or less
LOW_FIRE = 3        # fetch wood when the hearth has fewer logs than this
WOOD_LOAD = 5       # chop until carrying this many logs
FULL_HANDS = 5      # go home and store when carrying this many things
FOODS = ("vegetables", "berries")   # best food first


# --- helpers ---

def go_or(agent: Agent, place: str, action: Action) -> Action:
    # Walk to `place` first if the agent isn't there yet, otherwise do `action`.
    if agent.place != place:
        return Action("go", place)
    return action


def food_in(storage: Storage) -> str | None:
    return next((food for food in FOODS if storage.count(food) > 0), None)


def nearest_bush_with_berries(agent: Agent, world: World) -> str | None:
    names = [name for name, bush in world.bushes.items() if bush.berries > 0]
    if not names:
        return None
    return min(names, key=lambda name: world.world_map.distance(agent.place, name))


def someone_to_talk_to(agent: Agent, world: World) -> Agent | None:
    return next((other for other in world.agents
                if other is not agent and other.place == agent.place and not other.asleep and not other.dead), None)


# --- the brain ---

def decide(agent: Agent, world: World) -> Action:
    hearth = world.hearth
    night = world.clock.is_night()

    # 1. asleep: get up when rested in the daytime, or when very hungry
    if agent.asleep:
        if (not night and agent.energy >= RESTED) or agent.hunger >= STARVING:
            return Action("wake")
        return Action(CONTINUE)

    # 2. busy: finish what you started
    if agent.current is not None:
        return Action(CONTINUE)

    # 3. hungry: eat from hands, then from storage, then go pick berries
    if agent.hunger >= HUNGRY:
        food = food_in(agent.carrying)
        if food is not None:
            return Action("eat", food)
        food = food_in(world.storage)
        if food is not None:
            return go_or(agent, HOUSE, Action("eat", food))
        bush = nearest_bush_with_berries(agent, world)
        if bush is not None and agent.carrying.space() > 0:
            return go_or(agent, bush, Action("pick"))

    # 4. a dead fire that has enough wood: light it
    if agent.place == HOUSE and not hearth.burning and hearth.wood >= settings.HEARTH_MIN_WOOD_TO_LIGHT:
        return Action("light")

    # 5. carrying wood and at home: feed the fire
    wood = agent.carrying.count("wood")
    if wood > 0 and agent.place == HOUSE:
        return Action("add_wood", amount=wood)

    # 6. night or exhausted: go home and sleep
    if night or agent.energy <= TIRED:
        return go_or(agent, HOUSE, Action("sleep"))

    # 7. the fire is running low: fetch a load of wood
    if hearth.wood < LOW_FIRE:
        if wood >= WOOD_LOAD or agent.carrying.space() == 0:
            return Action("go", HOUSE)
        return go_or(agent, FOREST, Action("chop"))

    # 8. hands are full enough: bring things home and store them
    if agent.carrying.total() >= FULL_HANDS:
        if agent.place != HOUSE:
            return Action("go", HOUSE)
        item = next(name for name, count in agent.carrying.items.items() if count > 0)
        return Action("store", item, amount=agent.carrying.count(item))

    # 9. lonely and someone is here: talk
    if agent.social <= LONELY:
        if someone_to_talk_to(agent, world) is not None:
            return Action("talk")

    # 10. garden: harvest what's ready, plant seeds in empty plots
    if first_plot(world, PlotState.READY) is not None and agent.carrying.space() > 0:
        return go_or(agent, GARDEN, Action("harvest"))
    if first_plot(world, PlotState.EMPTY) is not None:
        if agent.carrying.count("seeds") > 0:
            return go_or(agent, GARDEN, Action("plant"))
        if world.storage.count("seeds") > 0:
            return go_or(agent, HOUSE, Action("take", "seeds"))

    # 11. otherwise gather berries
    bush = nearest_bush_with_berries(agent, world)
    if bush is not None and agent.carrying.space() > 0:
        return go_or(agent, bush, Action("pick"))

    # 12. nothing useful to do
    return Action("rest")


if __name__ == "__main__":
    from sim.world import create_world

    world = create_world()
    # start the clock at noon, so the test gives the same result at any time of day
    world.clock.start_time = world.clock.start_time.replace(hour=12, minute=0, second=0)
    ben = world.agents[1]

    # --- busy agents keep going ---
    ben.current = Action("chop")
    assert decide(ben, world).name == CONTINUE
    ben.current = None

    # --- hungry: eat what's in hands first ---
    ben.hunger = 7
    ben.carrying.add("berries", 2)
    assert decide(ben, world) == Action("eat", "berries")
    ben.carrying.take("berries", 2)

    # --- hungry, nothing in hands or storage: walk to the nearest bush ---
    action = decide(ben, world)
    print("hungry Ben decides:", action)
    assert action == Action("go", "north_bush")       # 7 tiles from the house
    ben.place = "north_bush"
    assert decide(ben, world) == Action("pick")
    ben.hunger = 3

    # --- full hands away from home: go home, then store ---
    ben.carrying.add("berries", 5)
    assert decide(ben, world) == Action("go", "house")
    ben.place = "house"
    assert decide(ben, world) == Action("store", "berries", amount=5)
    ben.carrying.take("berries", 5)

    # --- the fire is low: go chop wood ---
    world.hearth.wood = 1
    assert decide(ben, world) == Action("go", "forest")
    ben.place = "forest"
    assert decide(ben, world) == Action("chop")
    ben.carrying.add("wood", 5)
    assert decide(ben, world) == Action("go", "house")
    ben.place = "house"
    assert decide(ben, world) == Action("add_wood", amount=5)
    ben.carrying.take("wood", 5)
    world.hearth.wood = 6

    # --- tired: sleep; rested in the daytime: wake ---
    ben.energy = 2
    assert decide(ben, world) == Action("sleep")
    ben.asleep = True
    ben.energy = 9.5
    assert decide(ben, world) == Action("wake")       # it's noon

    # --- lonely, but nobody talks to the dead ---
    ana = world.agents[0]
    ben.asleep = False
    ben.place = ana.place = "house"
    for other in world.agents[2:]:
        other.place = "forest"                        # only Ana is here with Ben
    ben.social = LONELY
    assert decide(ben, world) == Action("talk")          # alive: Ben talks
    ana.dead = True
    action = decide(ben, world)
    print("lonely Ben next to dead Ana decides:", action)
    assert action != Action("talk")

    # --- the rule brain never chooses give, but as the fallback it lets a give in progress finish ---
    from sim.actions import step
    world = create_world()
    world.clock.start_time = world.clock.start_time.replace(hour=12, minute=0, second=0)
    ana, mia = world.agents[0], world.agents[4]
    ana.carrying.add("berries", 3)
    step(ana, Action("give", "berries", 3, "Mia"), world, settings.TICK_SECONDS)       # the model chose it
    assert decide(ana, world) == Action(CONTINUE)                                       # the fallback
    events = step(ana, decide(ana, world), world, settings.TICK_SECONDS)
    assert [e.kind for e in events] == ["finished", "received"] and mia.carrying.count("berries") == 3
    for agent in world.agents:                                                          # and never chooses it
        for hunger in (0, 7):
            agent.hunger = hunger
            assert decide(agent, world).name != "give"

    print("all brain tests passed")
