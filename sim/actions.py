"""Rules of the world: what each action needs (check) and what it does (finish)."""
from collections.abc import Callable
from dataclasses import dataclass

from sim import settings
from sim.action import Action
from sim.agent import Agent, clamp
from sim.resources import GardenPlot, PlotState, transfer
from sim.world import World

HOUSE = "house"
GARDEN = "garden"
FOREST = "forest"

# A check returns None if the action is allowed, or a short reason why not.
Check = Callable[[Agent, Action, World], str | None]
# A finish applies the result when the action is done.
Finish = Callable[[Agent, Action, World], str | None]

@dataclass
class Rule:
    seconds: int      # how long it takes ("go" is computed from the distance)
    check: Check
    finish: Finish


# --- helpers ---

def find_agent(world: World, name: str | None) -> Agent | None:
    return next((other for other in world.agents if other.name == name), None)


def first_plot(world: World, state: PlotState) -> GardenPlot | None:
    return next((plot for plot in world.plots if plot.state == state), None)


# --- go ---

def check_go(agent: Agent, action: Action, world: World) -> str | None:
    if action.target not in world.world_map.locations:
        return f"unknown place: {action.target}"
    if action.target == agent.place:
        return f"already at {action.target}"
    return None


def finish_go(agent: Agent, action: Action, world: World) -> None:
    agent.place = action.target


# --- pick berries ---

def check_pick(agent: Agent, action: Action, world: World) -> str | None:
    bush = world.bushes.get(agent.place)
    if bush is None:
        return "not at a bush"
    if bush.berries == 0:
        return "the bush is empty"
    if agent.carrying.space() == 0:
        return "hands are full"
    return None


def finish_pick(agent: Agent, action: Action, world: World) -> None:
    bush = world.bushes[agent.place]
    picked = bush.pick(min(settings.PICK_AMOUNT, agent.carrying.space()))
    agent.carrying.add("berries", picked)


# --- eat ---

def check_eat(agent: Agent, action: Action, world: World) -> str | None:
    if action.target not in settings.FOOD_VALUE:
        return f"{action.target} is not food"
    in_hands = agent.carrying.count(action.target) > 0
    in_storage = agent.place == HOUSE and world.storage.count(action.target) > 0
    if not (in_hands or in_storage):
        return f"no {action.target} in hands or here"
    return None


def finish_eat(agent: Agent, action: Action, world: World) -> None:
    got = agent.carrying.take(action.target, 1)
    if got == 0 and agent.place == HOUSE:
        got = world.storage.take(action.target, 1)
    if got == 1:
        agent.eat(action.target)


# --- store / take (house storage) ---

def check_store(agent: Agent, action: Action, world: World) -> str | None:
    if agent.place != HOUSE:
        return "the storage is in the house"
    if action.target not in settings.STORAGE_ITEMS:
        return f"unknown item: {action.target}"
    if action.amount < 1:
        return "amount must be at least 1"
    if agent.carrying.count(action.target) == 0:
        return f"no {action.target} in hands"
    return None


def finish_store(agent: Agent, action: Action, world: World) -> None:
    transfer(agent.carrying, world.storage, action.target, action.amount)


def check_take(agent: Agent, action: Action, world: World) -> str | None:
    if agent.place != HOUSE:
        return "the storage is in the house"
    if action.target not in settings.STORAGE_ITEMS:
        return f"unknown item: {action.target}"
    if action.amount < 1:
        return "amount must be at least 1"
    if world.storage.count(action.target) == 0:
        return f"no {action.target} in storage"
    if agent.carrying.space() == 0:
        return "hands are full"
    return None


def finish_take(agent: Agent, action: Action, world: World) -> None:
    transfer(world.storage, agent.carrying, action.target, action.amount)


# --- garden ---

def check_plant(agent: Agent, action: Action, world: World) -> str | None:
    if agent.place != GARDEN:
        return "not in the garden"
    if agent.carrying.count("seeds") == 0:
        return "no seeds in hands"
    if first_plot(world, PlotState.EMPTY) is None:
        return "no empty plot"
    return None


def finish_plant(agent: Agent, action: Action, world: World) -> None:
    plot = first_plot(world, PlotState.EMPTY)
    if plot is not None and agent.carrying.take("seeds", 1) == 1:
        plot.plant()


def check_harvest(agent: Agent, action: Action, world: World) -> str | None:
    if agent.place != GARDEN:
        return "not in the garden"
    if first_plot(world, PlotState.READY) is None:
        return "nothing is ready to harvest"
    if agent.carrying.space() == 0:
        return "hands are full"
    return None


def finish_harvest(agent: Agent, action: Action, world: World) -> None:
    plot = first_plot(world, PlotState.READY)
    if plot is not None:
        plot.harvest(agent.carrying)


# --- wood and fire ---

def check_chop(agent: Agent, action: Action, world: World) -> str | None:
    if agent.place != FOREST:
        return "not in the forest"
    if agent.carrying.space() == 0:
        return "hands are full"
    return None


def finish_chop(agent: Agent, action: Action, world: World) -> None:
    agent.carrying.add("wood", settings.CHOP_WOOD)


def check_add_wood(agent: Agent, action: Action, world: World) -> str | None:
    if agent.place != HOUSE:
        return "the hearth is in the house"
    if action.amount < 1:
        return "amount must be at least 1"
    have = agent.carrying.count("wood")
    if have < action.amount:
        return f"only {have} wood in hands"
    return None


def finish_add_wood(agent: Agent, action: Action, world: World) -> None:
    moved = agent.carrying.take("wood", action.amount)
    world.hearth.add_wood(moved)


def check_light(agent: Agent, action: Action, world: World) -> str | None:
    if agent.place != HOUSE:
        return "the hearth is in the house"
    if world.hearth.burning:
        return "the fire is already burning"
    if world.hearth.wood < settings.HEARTH_MIN_WOOD_TO_LIGHT:
        return (f"needs at least {settings.HEARTH_MIN_WOOD_TO_LIGHT} logs, "
                f"the hearth has {world.hearth.wood}")
    return None


def finish_light(agent: Agent, action: Action, world: World) -> None:
    world.hearth.light()


# --- people ---

def others_here(agent: Agent, world: World) -> list[Agent]:
    # everyone else awake and alive at the agent's place
    return [other for other in world.agents
            if other is not agent and other.place == agent.place and not other.asleep and not other.dead]


def conversation(agent: Agent, world: World) -> list[Agent]:
    # the others in the agent's conversation: everyone here who is doing talk
    return [other for other in others_here(agent, world)
            if other.current is not None and other.current.name == "talk"]


def check_talk(agent: Agent, action: Action, world: World) -> str | None:
    # talk has no target: it means "I join the conversation here"
    if not others_here(agent, world):
        return "nobody here to talk to"
    return None


def talk_outcome(group: list[Agent]) -> dict[str, str]:
    # The "finished" detail for each member of a conversation, by name.
    # Members who said at least TALK_MIN_LINES lines qualify; it is only a real
    # conversation if at least 2 qualify.
    qualified = [member for member in group if member.talk_lines >= settings.TALK_MIN_LINES]
    details = {}
    for member in group:
        names = ", ".join(other.name for other in group if other is not member)
        if len(qualified) < 2:
            details[member.name] = "not enough was said"
        elif member in qualified:
            details[member.name] = f"with {names}"
        else:
            details[member.name] = f"said too little (with {names})"
    return details


def finish_talk(agent: Agent, action: Action, world: World) -> str | None:
    # the first talk to finish ends the conversation for everyone in it.
    # Members who said enough gain social once, if at least 2 of them did.
    # Alone at the end = "no answer". step() logs a "finished" event for the other members.
    members = conversation(agent, world)
    if not members:
        return "no answer"
    group = [agent] + members
    qualified = [member for member in group if member.talk_lines >= settings.TALK_MIN_LINES]
    if len(qualified) >= 2:
        for member in qualified:
            member.talked()
    for other in members:
        stop_current(other)
    return talk_outcome(group)[agent.name]


# --- give: from the giver's hands into another person's hands ---

def check_give(agent: Agent, action: Action, world: World) -> str | None:
    if not action.to:                                  # None or ""
        return "say who to give it to"
    receiver = find_agent(world, action.to)
    if receiver is None:
        return f"unknown person: {action.to}"
    if receiver is agent:
        return "you can't give to yourself"
    if receiver.place != agent.place:
        return f"{receiver.name} is not here"          # never where they are
    if receiver.dead:                                  # before asleep: a collapsed body is both
        return f"{receiver.name} is dead"
    if receiver.asleep:
        return f"{receiver.name} is asleep"
    if action.target not in settings.STORAGE_ITEMS:
        return f"unknown item: {action.target}"
    if action.amount < 1:
        return "amount must be at least 1"
    if agent.carrying.count(action.target) == 0:
        return f"no {action.target} in hands"
    if receiver.carrying.space() == 0:
        return f"{receiver.name}'s hands are full"
    return None


def finish_give(agent: Agent, action: Action, world: World) -> str:
    # The receiver is checked again: they may have changed since the give started.
    # Then as much moves as the giver has and the receiver can hold; the giver keeps the rest.
    # step() logs the receiver's "received" event.
    receiver = find_agent(world, action.to)            # check_give made sure they exist
    if receiver.place != agent.place:
        return f"nothing given, {receiver.name} left"
    if receiver.dead:
        return f"nothing given, {receiver.name} is dead"
    if receiver.asleep:
        return f"nothing given, {receiver.name} is asleep"
    if receiver.carrying.space() == 0:
        return f"nothing given, {receiver.name}'s hands are full"
    moved = transfer(agent.carrying, receiver.carrying, action.target, action.amount)
    if moved == 0:
        return f"nothing given, no {action.target} in hands"
    return f"{moved} {action.target} to {receiver.name}"


# --- rest and sleep ---

def check_rest(agent: Agent, action: Action, world: World) -> str | None:
    return None


def finish_rest(agent: Agent, action: Action, world: World) -> None:
    agent.energy = clamp(agent.energy + settings.REST_ENERGY)


def check_sleep(agent: Agent, action: Action, world: World) -> str | None:
    return None   # asleep agents are stopped earlier, in check()


def finish_sleep(agent: Agent, action: Action, world: World) -> None:
    agent.asleep = True


def check_wake(agent: Agent, action: Action, world: World) -> str | None:
    if not agent.asleep:
        return "already awake"
    return None


def finish_wake(agent: Agent, action: Action, world: World) -> None:
    agent.asleep = False


# --- the table of all actions ---

RULES: dict[str, Rule] = {
    "go":       Rule(0, check_go, finish_go),
    "pick":     Rule(settings.PICK_SECONDS, check_pick, finish_pick),
    "eat":      Rule(settings.EAT_SECONDS, check_eat, finish_eat),
    "store":    Rule(settings.STORE_SECONDS, check_store, finish_store),
    "take":     Rule(settings.STORE_SECONDS, check_take, finish_take),
    "plant":    Rule(settings.PLANT_SECONDS, check_plant, finish_plant),
    "harvest":  Rule(settings.HARVEST_SECONDS, check_harvest, finish_harvest),
    "chop":     Rule(settings.CHOP_SECONDS, check_chop, finish_chop),
    "add_wood": Rule(settings.ADD_WOOD_SECONDS, check_add_wood, finish_add_wood),
    "light":    Rule(settings.LIGHT_SECONDS, check_light, finish_light),
    "talk":     Rule(settings.TALK_SECONDS, check_talk, finish_talk),
    "give":     Rule(settings.GIVE_SECONDS, check_give, finish_give),
    "rest":     Rule(settings.REST_SECONDS, check_rest, finish_rest),
    "sleep":    Rule(0, check_sleep, finish_sleep),
    "wake":     Rule(0, check_wake, finish_wake),
}


def check(agent: Agent, action: Action, world: World) -> str | None:
    """None if the agent may start this action now, otherwise the reason it may not."""
    rule = RULES.get(action.name)
    if rule is None:
        return f"unknown action: {action.name}"
    if agent.asleep and action.name != "wake":
        return "asleep: can only wake up"
    return rule.check(agent, action, world)


def duration_of(agent: Agent, action: Action, world: World) -> int:
    if action.name == "go":
        return world.world_map.walk_seconds(agent.place, action.target)
    return RULES[action.name].seconds


# --- part C: running actions over time ---

CONTINUE = "continue"


@dataclass
class Event:
    seconds: int      # sim time when it happened, from world.clock.seconds()
    agent: str
    kind: str         # "started", "finished", "cancelled", "impossible", "waiting", "collapsed", "died",
                      # "received" (the other side of a give)
    action: str
    detail: str = ""


def needs_decision(agent: Agent, world: World) -> bool:
    # Awake agents decide every tick; sleeping agents once per sim hour.
    if not agent.asleep:
        return True
    return world.clock.seconds() % settings.SLEEP_DECISION_SECONDS == 0


def stop_current(agent: Agent) -> None:
    agent.current = None
    agent.progress = 0
    agent.duration = 0


def body_rules(agent: Agent, world: World) -> list[Event]:
    # What the body does on its own after the needs change: dying and collapsing.
    now = world.clock.seconds()
    events: list[Event] = []

    if not agent.dead and agent.starving >= settings.STARVE_SECONDS:
        agent.dead = True
        stop_current(agent)
        events.append(Event(now, agent.name, "died", "", "starved"))
        return events

    if not agent.dead and not agent.asleep and agent.energy <= settings.NEED_MIN:
        if agent.current is not None:
            events.append(Event(now, agent.name, "cancelled", agent.current.name, "collapsed"))
        stop_current(agent)
        agent.asleep = True
        events.append(Event(now, agent.name, "collapsed", ""))
    return events


@dataclass
class Message:
    tick: int
    speaker: str
    listeners: list[str]   # everyone who heard it; [] = nobody
    text: str


def speak(speaker: Agent, text: str, world: World, awake: bool | None = None) -> Message | None:
    # Everyone awake and alive at the speaker's place hears the line at once.
    # Returns one Message listing everyone who heard it (empty list if nobody did),
    # or None if nothing was said.
    # Speaking is not an action: it changes nothing about what anyone is doing.
    # `awake`: whether the speaker counts as awake for this line. The caller passes it
    # when the step may just have changed it ("sleep" + "Good night");
    # left out, the speaker's current state is used.
    if awake is None:
        awake = not speaker.asleep
    if speaker.dead or not awake:
        return None
    text = text.strip()[:settings.SAY_MAX_CHARS]
    if text == "":
        return None

    now = world.clock.ticks
    listeners = [other.name for other in world.agents
                 if other is not speaker and other.place == speaker.place
                 and not other.asleep and not other.dead]
    return Message(now, speaker.name, listeners, text)


def count_line(agent: Agent, message: Message | None) -> None:
    # A line really said (speak returned a Message) while doing talk counts once,
    # however many listeners heard it. Lines said during other actions don't count.
    if message is not None and agent.current is not None and agent.current.name == "talk":
        agent.talk_lines += 1


def step(agent: Agent, decision: Action, world: World, seconds: int) -> list[Event]:
    # Apply one decision for one tick. Returns what happened, for the log.
    now = world.clock.seconds()
    events: list[Event] = []

    # Choosing exactly the action already in progress (same name, target and
    # amount) counts as "continue": nothing is cancelled and progress stays.
    if decision.name == "talk":
        decision = Action("talk")   # talk takes no target; one given by mistake is ignored
    # "sleep" while asleep is the same: the agent is already doing it, so it counts as "continue"
    # (no event, stays asleep). The decision row still stores what was answered.
    if decision.name == "sleep" and agent.asleep:
        decision = Action(CONTINUE)
    if decision.name != CONTINUE and decision != agent.current:
        # Choosing anything else stops the current action,
        # even if the new choice turns out to be impossible.
        if agent.current is not None:
            events.append(Event(now, agent.name, "cancelled", agent.current.name,
                                f"{agent.progress}/{agent.duration} s done, chose {decision.name}"))
            stop_current(agent)
        reason = check(agent, decision, world)
        if reason is not None:
            events.append(Event(now, agent.name, "impossible", decision.name, reason))
            return events
        agent.current = decision
        agent.duration = duration_of(agent, decision, world)
        if decision.name == "talk":
            agent.talk_lines = 0            # a new talk starts counting from 0
        events.append(Event(now, agent.name, "started", decision.name, f"{agent.duration} s"))
    elif agent.current is None:
        # "continue" with nothing to continue: the agent waits (not logged while asleep)
        if not agent.asleep:
            events.append(Event(now, agent.name, "waiting", CONTINUE))
        return events

    # this tick's time counts toward the action, including the tick it started in
    agent.progress += seconds
    if agent.progress >= agent.duration:
        finished = agent.current
        # the conversation, taken before finish_talk ends it for everyone
        members = conversation(agent, world) if finished.name == "talk" else []
        outcome = talk_outcome([agent] + members)
        # a give: the receiver's count of that item before finish_give, to see what really arrived
        receiver = find_agent(world, finished.to) if finished.name == "give" else None
        before = receiver.carrying.count(finished.target) if receiver is not None else 0
        details = RULES[finished.name].finish(agent, finished, world)
        events.append(Event(now, agent.name, "finished", finished.name, (details or "")))
        # the other members' talks ended too (finish_talk stopped them): one event each
        for other in members:
            events.append(Event(now, other.name, "finished", "talk", outcome[other.name]))
        # the receiver's side of a give, only if something moved; what they are doing goes on
        if receiver is not None:
            got = receiver.carrying.count(finished.target) - before
            if got > 0:
                events.append(Event(now, receiver.name, "received", "give",
                                    f"{got} {finished.target} from {agent.name}"))
        stop_current(agent)
    return events


if __name__ == "__main__":
    from sim.world import create_world

    world = create_world()
    ana = world.agents[0]
    ben = world.agents[1]

    def run(agent: Agent, action: Action) -> str | None:
        """Check, then finish at once (part C will add the waiting)."""
        reason = check(agent, action, world)
        if reason is None:
            RULES[action.name].finish(agent, action, world)
        return reason

    # --- go ---
    assert duration_of(ben, Action("go", "forest"), world) == 18 * 45   # 18 tiles
    assert run(ben, Action("go", "forest")) is None
    assert ben.place == "forest"
    assert run(ben, Action("go", "forest")) == "already at forest"
    assert run(ben, Action("go", "moon")) == "unknown place: moon"

    # --- chop ---
    assert run(ben, Action("chop")) is None
    assert ben.carrying.count("wood") == 1
    assert run(ben, Action("pick")) == "not at a bush"

    # --- pick ---
    run(ben, Action("go", "north_bush"))
    assert run(ben, Action("pick")) is None
    assert ben.carrying.count("berries") == 5          # bush started with 6
    assert world.bushes["north_bush"].berries == 1

    # --- store and eat ---
    run(ben, Action("go", "house"))
    assert run(ben, Action("store", "berries", amount=5)) is None
    assert world.storage.count("berries") == 5
    assert run(ben, Action("eat", "vegetables")) == "no vegetables in hands or here"
    assert run(ben, Action("eat", "berries")) is None   # from storage
    assert ben.hunger == 2
    assert world.storage.count("berries") == 4

    # --- store / take: a negative or zero amount must not create food out of nothing ---
    ben.carrying.add("berries", 2)
    assert run(ben, Action("store", "berries", amount=-5)) == "amount must be at least 1"
    assert run(ben, Action("store", "berries", amount=0)) == "amount must be at least 1"
    assert run(ben, Action("take", "berries", amount=-5)) == "amount must be at least 1"
    assert run(ben, Action("take", "berries", amount=0)) == "amount must be at least 1"
    assert ben.carrying.count("berries") == 2 and world.storage.count("berries") == 4   # nothing moved
    ben.carrying.take("berries", 2)

    # --- fire ---
    assert run(ben, Action("add_wood", amount=5)) == "only 1 wood in hands"
    assert run(ben, Action("add_wood", amount=1)) is None
    assert world.hearth.wood == 4
    assert run(ben, Action("light")) == "the fire is already burning"

    # --- talk ---
    # run() calls finish directly and Ana isn't talking back, so nobody gains anything
    here = ben.place
    for other in world.agents:
        other.place = "forest"
    ben.place = here
    assert run(ben, Action("talk")) == "nobody here to talk to"
    ana.place = here
    ana.asleep = True
    assert run(ben, Action("talk")) == "nobody here to talk to"   # asleep doesn't count
    ana.asleep = False
    assert run(ben, Action("talk")) is None
    assert ben.social == 7 and ana.social == 7
    # --- garden ---
    assert run(ben, Action("take", "seeds", amount=2)) is None
    assert ben.carrying.count("seeds") == 2
    run(ben, Action("go", "garden"))
    assert run(ben, Action("plant")) is None
    assert world.plots[0].state == PlotState.PLANTED
    assert ben.carrying.count("seeds") == 1
    assert run(ben, Action("harvest")) == "nothing is ready to harvest"

    # --- sleep ---
    assert run(ben, Action("sleep")) is None
    assert run(ben, Action("pick")) == "asleep: can only wake up"
    assert run(ben, Action("wake")) is None
    assert run(ben, Action("wake")) == "already awake"

    # --- nonsense ---
    assert run(ben, Action("fly")) == "unknown action: fly"

    # === part C: actions over time ===
    world = create_world()
    leo = world.agents[3]
    leo.place = "north_bush"
    tick = settings.TICK_SECONDS
    keep_going = Action(CONTINUE)

    def kinds(events: list[Event]) -> list[str]:
        return [event.kind for event in events]

    # --- an action takes time; the result comes at the end ---
    assert kinds(step(leo, Action("pick"), world, tick)) == ["started"]
    for _ in range(18):                       # 1 + 18 ticks = 570 s of 600
        step(leo, keep_going, world, tick)
    assert leo.current.name == "pick" and leo.progress == 570
    assert leo.carrying.count("berries") == 0           # nothing yet
    assert kinds(step(leo, keep_going, world, tick)) == ["finished"]
    assert leo.carrying.count("berries") == 5
    assert leo.current is None

    # --- "continue" with nothing to do = waiting ---
    assert kinds(step(leo, keep_going, world, tick)) == ["waiting"]

    # --- choosing something else cancels, and gives nothing ---
    step(leo, Action("pick"), world, tick)
    for _ in range(5):
        step(leo, keep_going, world, tick)
    events = step(leo, Action("eat", "berries"), world, tick)
    print("cancel:", events[0])
    assert kinds(events) == ["cancelled", "started"]
    assert events[0].detail == "180/600 s done, chose eat"
    assert world.bushes["north_bush"].berries == 1      # the bush was not picked
    for _ in range(9):                                   # eat: 300 s = 10 ticks
        step(leo, keep_going, world, tick)
    assert leo.hunger == 2 and leo.current is None

    # --- an impossible choice still cancels the current action ---
    step(leo, Action("pick"), world, tick)
    events = step(leo, Action("chop"), world, tick)
    assert kinds(events) == ["cancelled", "impossible"]
    assert events[1].detail == "not in the forest"
    assert leo.current is None

    # --- sleep starts at once; asleep agents decide once an hour ---
    assert kinds(step(leo, Action("sleep"), world, tick)) == ["started", "finished"]
    assert leo.asleep
    assert needs_decision(leo, world)                    # sim time 0 = on the hour
    world.clock.advance()
    assert not needs_decision(leo, world)                # 30 s past the hour
    assert step(leo, keep_going, world, tick) == []      # sleeping quietly
    # "sleep" while asleep = continue: no event, still asleep; anything but wake stays impossible
    assert step(leo, Action("sleep"), world, tick) == [] and leo.asleep and leo.current is None
    assert step(leo, Action("sleep", "house", 3), world, tick) == [] and leo.asleep   # whatever else it holds
    events = step(leo, Action("pick"), world, tick)
    assert [(e.kind, e.detail) for e in events] == [("impossible", "asleep: can only wake up")]
    assert leo.asleep
    assert kinds(step(leo, Action("wake"), world, tick)) == ["started", "finished"]
    assert not leo.asleep

    # --- talk: only counts if someone else here talks too ---
    world = create_world()
    ana, ben, vera, leo, mia = world.agents
    for agent in world.agents:
        agent.place = "forest"
    ana.place = ben.place = "house"

    # one-sided: Ana talks, Ben does nothing
    assert kinds(step(ana, Action("talk"), world, tick)) == ["started"]
    for _ in range(18):                                  # 1 + 18 ticks = 570 s of 600
        step(ana, keep_going, world, tick)
    events = step(ana, keep_going, world, tick)
    assert kinds(events) == ["finished"]
    assert events[0].detail == "no answer"
    assert ana.social == 7 and ben.social == 7           # nobody gained anything

    def say(agent: Agent, text: str) -> None:
        count_line(agent, speak(agent, text, world))   # what main.tick does after step

    # both sides: Ana starts, Ben joins 5 ticks later; each says 2 lines
    step(ana, Action("talk"), world, tick)               # Ana: 30 s
    say(ana, "Ben, got a minute?")
    for _ in range(5):
        step(ana, keep_going, world, tick)               # Ana: 180 s
    assert kinds(step(ben, Action("talk"), world, tick)) == ["started"]
    say(ben, "Sure.")
    for _ in range(13):
        step(ana, keep_going, world, tick)               # Ana: 570 s
        step(ben, keep_going, world, tick)
    say(ana, "The fire needs wood.")
    say(ben, "I'll chop some.")
    assert (ana.talk_lines, ben.talk_lines) == (2, 2)
    events = step(ana, keep_going, world, tick)          # Ana: 600 s, done
    assert kinds(events) == ["finished", "finished"]
    assert events[0].detail == "with Ben"
    assert (events[1].agent, events[1].detail) == ("Ben", "with Ana")   # Ben's side is logged too
    assert ana.social == 9 and ben.social == 9           # +2 each, once
    assert ana.current is None and ben.current is None   # Ben's talk ended too
    assert kinds(step(ben, keep_going, world, tick)) == ["waiting"]
    assert ben.social == 9                               # no second reward

    # one-sided talk in company: Ana says 2 lines, Ben says nothing -> nobody gets anything
    step(ana, Action("talk"), world, tick)
    step(ben, Action("talk"), world, tick)
    assert (ana.talk_lines, ben.talk_lines) == (0, 0)    # a new talk starts back at 0
    say(ana, "Ben?")
    say(ana, "Ben, are you listening?")
    for _ in range(18):
        step(ana, keep_going, world, tick)
        step(ben, keep_going, world, tick)
    events = step(ana, keep_going, world, tick)
    assert [(event.agent, event.detail) for event in events] == [
        ("Ana", "not enough was said"), ("Ben", "not enough was said")]
    assert ana.social == 9 and ben.social == 9           # unchanged
    assert ana.current is None and ben.current is None   # Ben's talk ended anyway

    # a group: Ana, Ben and Vera talk at the house; Leo is there but only resting.
    # Ana and Ben say 2 lines each, Vera only 1.
    vera.place = leo.place = "house"
    for agent in world.agents:
        agent.social = 5
    step(ana, Action("talk"), world, tick)               # Ana is first: she finishes first
    step(ben, Action("talk"), world, tick)
    step(vera, Action("talk", "Ana"), world, tick)       # a target by mistake is ignored
    assert vera.current == Action("talk")
    step(leo, Action("rest"), world, tick)
    for agent in (ana, ben):
        say(agent, "Hello.")
        say(agent, "Nice evening.")
    say(vera, "Hm.")
    say(leo, "Can you all be quiet?")                    # said while resting: doesn't count
    assert leo.talk_lines == 0
    for _ in range(18):
        step(ana, keep_going, world, tick)
    events = step(ana, keep_going, world, tick)
    assert [(event.agent, event.kind, event.detail) for event in events] == [
        ("Ana", "finished", "with Ben, Vera"),
        ("Ben", "finished", "with Ana, Vera"),
        ("Vera", "finished", "said too little (with Ana, Ben)"),
    ]
    assert (ana.social, ben.social, vera.social) == (7, 7, 5)     # +2 for the two who spoke enough
    assert leo.social == 5 and leo.current == Action("rest")       # not in the conversation
    assert ana.current is None and ben.current is None and vera.current is None

    # repeating talk counts as continue: the lines said so far stay
    world = create_world()
    ana, ben, vera, leo, mia = world.agents
    ana.place = ben.place = "house"
    step(ana, Action("talk"), world, tick)
    say(ana, "Morning, Ben.")
    step(ana, Action("talk"), world, tick)
    assert ana.talk_lines == 1
    say(ana, "Sleep well?")
    assert ana.talk_lines == 2

    # --- choosing the action already in progress = continue ---
    world = create_world()
    ana, ben, vera, leo, mia = world.agents
    ana.place = vera.place = leo.place = "house"
    step(leo, Action("talk"), world, tick)               # Leo: 30 s
    events = step(leo, Action("talk"), world, tick)
    assert "cancelled" not in kinds(events) and "started" not in kinds(events)
    assert leo.current == Action("talk") and leo.progress == 60
    events = step(leo, Action("rest"), world, tick)      # something else still cancels
    assert kinds(events) == ["cancelled", "started"]
    assert leo.current == Action("rest") and leo.progress == tick

    # --- sleepers are asked on the full clock hour ---
    world = create_world()
    mia = world.agents[4]
    mia.asleep = True
    for _ in range(3600 // tick):                        # one sim hour
        world.clock.advance()
    assert world.clock.now().hour == settings.SIM_START_HOUR + 1
    assert world.clock.now().minute == 0
    assert needs_decision(mia, world)
    world.clock.advance()
    assert not needs_decision(mia, world)

    # === body rules: dying and collapsing ===

    # --- starving to death ---
    world = create_world()
    ben = world.agents[1]
    ben.place = "forest"
    step(ben, Action("chop"), world, tick)
    ben.hunger = 10
    ben.starving = settings.STARVE_SECONDS - tick
    ben.update(tick)
    events = body_rules(ben, world)
    assert kinds(events) == ["died"]
    assert ben.dead and ben.current is None
    assert body_rules(ben, world) == []                  # dies only once

    # --- collapsing from exhaustion ---
    leo = world.agents[3]
    leo.place = "forest"
    step(leo, Action("chop"), world, tick)
    leo.energy = tick / settings.ENERGY_SECONDS_AWAKE / 2   # just above 0, gone after one tick
    leo.update(tick)
    events = body_rules(leo, world)
    assert kinds(events) == ["cancelled", "collapsed"]
    assert events[0].action == "chop" and events[0].detail == "collapsed"
    assert leo.asleep and leo.current is None
    assert body_rules(leo, world) == []                  # asleep now: no second collapse

    # --- the dead don't count as company ---
    ana = world.agents[0]
    for agent in world.agents:
        agent.place = "house"
    ana.place = ben.place = "forest"                     # Ben died in the forest
    assert check(ana, Action("talk"), world) == "nobody here to talk to"

    # === speak: lines heard by everyone awake at the same place ===
    world = create_world()
    ana, ben, vera, leo, mia = world.agents
    ana.place = ben.place = vera.place = leo.place = "house"
    mia.place = "garden"                 # another place
    vera.asleep = True
    leo.dead = True

    def listeners(message: Message | None) -> list[str]:
        assert message is not None
        return message.listeners

    # Ben hears; Vera is asleep, Leo is dead, Mia is away; Ana doesn't hear herself
    message = speak(ana, "Dinner is ready.", world)
    assert listeners(message) == ["Ben"]
    assert message == Message(world.clock.ticks, "Ana", ["Ben"], "Dinner is ready.")

    # two listeners: Mia comes home
    mia.place = "house"
    assert listeners(speak(ana, "Dinner is ready.", world)) == ["Ben", "Mia"]

    # speaking changes nothing about what anyone is doing
    ben.current, ben.progress = Action("eat", "berries"), 60
    before = (ben.social, ana.social)
    speak(ana, "Eat slowly.", world)
    assert ben.current == Action("eat", "berries") and ben.progress == 60
    assert (ben.social, ana.social) == before

    # asleep or dead speakers say nothing
    assert speak(vera, "Hello?", world) is None
    assert speak(leo, "Hello?", world) is None

    # nobody there: still said, with an empty list of listeners
    mia.place = "forest"
    message = speak(mia, "Is anyone here?", world)
    assert listeners(message) == [] and message.text == "Is anyone here?"

    # length: stripped, cut to SAY_MAX_CHARS, empty means nothing
    message = speak(ana, "  " + "a" * 300 + "  ", world)
    assert message is not None and len(message.text) == settings.SAY_MAX_CHARS == 200
    assert speak(ana, "", world) is None
    assert speak(ana, "   \n ", world) is None
    message = speak(ana, "  hi  ", world)
    assert message is not None and message.text == "hi"

    # the caller can say the speaker counts as awake: "sleep" + "Good night"
    vera.place = "house"
    assert speak(vera, "Good night", world) is None                  # asleep now: silent
    assert listeners(speak(vera, "Good night", world, awake=True)) == ["Ana", "Ben"]
    assert speak(leo, "Good night", world, awake=True) is None       # the dead never speak
    assert speak(ana, "Hi", world, awake=False) is None

    # === give ===
    world = create_world()
    ana, ben, vera, leo, mia = world.agents              # everyone starts at the house

    def items(world: World) -> int:
        """Every item in the world that a give could move: all hands plus storage."""
        return sum(agent.carrying.total() for agent in world.agents) + world.storage.total()

    def give(to: str | None, target: str | None = "berries", amount: int = 3) -> Action:
        return Action("give", target, amount, to)

    def reason(agent: Agent, action: Action) -> str | None:
        return check(agent, action, world)

    # --- every impossible reason, in the order they are checked ---
    ana.carrying.add("berries", 5)
    assert reason(ana, Action("give", "berries", 3)) == "say who to give it to"      # no `to`
    assert reason(ana, give("")) == "say who to give it to"
    assert reason(ana, give("Bob")) == "unknown person: Bob"
    assert reason(ana, give("mia")) == "unknown person: mia"                          # names are exact
    assert reason(ana, give("Ana")) == "you can't give to yourself"
    leo.place = "forest"
    assert reason(ana, give("Leo")) == "Leo is not here"                              # not where he is
    vera.dead = vera.asleep = True                                                    # collapsed, then died
    assert reason(ana, give("Vera")) == "Vera is dead"
    ben.asleep = True
    assert reason(ana, give("Ben")) == "Ben is asleep"
    assert reason(ana, give("Mia", "stones")) == "unknown item: stones"
    assert reason(ana, give("Mia", None)) == "unknown item: None"
    assert reason(ana, give("Mia", amount=0)) == "amount must be at least 1"
    assert reason(ana, give("Mia", amount=-2)) == "amount must be at least 1"
    assert reason(ana, give("Mia", "wood")) == "no wood in hands"
    mia.carrying.add("wood", settings.CARRY_MAX)
    assert reason(ana, give("Mia")) == "Mia's hands are full"
    mia.carrying.take("wood", settings.CARRY_MAX)
    assert reason(ana, give("Mia")) is None
    ana.asleep = True
    assert reason(ana, give("Mia")) == "asleep: can only wake up"                     # the giver too
    ana.asleep = False
    # an impossible give is an event like any other, and nothing moves
    before = items(world)
    events = step(ana, give("Leo"), world, tick)
    assert [(e.kind, e.detail) for e in events] == [("impossible", "Leo is not here")]
    assert "forest" not in events[0].detail and items(world) == before

    # --- a normal give: 1 min; the receiver's own action goes on, nobody gains social ---
    step(mia, Action("rest"), world, tick)                # Mia: rest, 30 s done
    socials = (ana.social, mia.social)
    before = items(world)
    assert kinds(step(ana, give("Mia"), world, tick)) == ["started"]
    assert ana.current == give("Mia") and mia.carrying.count("berries") == 0   # nothing until the end
    events = step(ana, keep_going, world, tick)
    assert [(e.agent, e.kind, e.action, e.detail) for e in events] == [
        ("Ana", "finished", "give", "3 berries to Mia"),
        ("Mia", "received", "give", "3 berries from Ana")]
    assert ana.carrying.count("berries") == 2 and mia.carrying.count("berries") == 3
    assert ana.current is None
    assert mia.current == Action("rest") and mia.progress == tick     # not interrupted
    assert (ana.social, mia.social) == socials and items(world) == before

    # --- more than the giver has: what she has moves ---
    events = step(ana, give("Mia", amount=5), world, tick) + step(ana, keep_going, world, tick)
    assert [e.detail for e in events if e.kind != "started"] == ["2 berries to Mia", "2 berries from Ana"]
    assert ana.carrying.count("berries") == 0 and mia.carrying.count("berries") == 5
    assert items(world) == before

    # --- more than fits: what fits moves, the giver keeps the rest ---
    ana.carrying.add("berries", 4)
    mia.carrying.add("wood", 3)                           # Mia: 5 berries + 3 wood, 2 more fit
    before = items(world)
    events = step(ana, give("Mia", amount=4), world, tick) + step(ana, keep_going, world, tick)
    assert [e.detail for e in events if e.kind != "started"] == ["2 berries to Mia", "2 berries from Ana"]
    assert ana.carrying.count("berries") == 2 and mia.carrying.total() == settings.CARRY_MAX
    assert items(world) == before
    assert reason(ana, give("Mia", amount=1)) == "Mia's hands are full"

    # --- exactly full hands: everything asked for fits, and then the hands are full ---
    mia.carrying.take("wood", 2)                          # 2 more fit
    before = items(world)
    events = step(ana, give("Mia", amount=2), world, tick) + step(ana, keep_going, world, tick)
    assert [e.detail for e in events if e.kind != "started"] == ["2 berries to Mia", "2 berries from Ana"]
    assert mia.carrying.space() == 0 and ana.carrying.count("berries") == 0 and items(world) == before

    # --- the receiver changes before the give finishes: nothing moves, the detail says why ---
    def changed(change, detail: str) -> None:
        world = create_world()
        ana, mia = world.agents[0], world.agents[4]
        ana.carrying.add("berries", 3)
        step(ana, Action("give", "berries", 3, "Mia"), world, tick)
        change(mia)
        before = items(world)
        events = step(ana, Action(CONTINUE), world, tick)
        assert [(e.agent, e.kind, e.detail) for e in events] == [("Ana", "finished", detail)], events
        assert ana.carrying.count("berries") == 3 and mia.carrying.count("berries") == 0
        assert items(world) == before and ana.current is None

    def leave(mia: Agent) -> None:
        mia.place = "garden"

    def fall_asleep(mia: Agent) -> None:
        mia.asleep = True

    def die(mia: Agent) -> None:
        mia.dead = True

    def fill_hands(mia: Agent) -> None:
        mia.carrying.add("wood", settings.CARRY_MAX)

    changed(leave, "nothing given, Mia left")             # where she went is not said
    changed(fall_asleep, "nothing given, Mia is asleep")
    changed(die, "nothing given, Mia is dead")
    changed(fill_hands, "nothing given, Mia's hands are full")

    # --- the same give again = continue; another person or amount = cancelled, started again ---
    world = create_world()
    ana, ben, vera, leo, mia = world.agents
    ana.carrying.add("berries", 6)
    before = items(world)
    step(ana, give("Mia"), world, tick)
    events = step(ana, give("Mia"), world, tick)          # the same: counts as continue, so it finishes
    assert kinds(events) == ["finished", "received"] and mia.carrying.count("berries") == 3
    step(ana, give("Mia", amount=1), world, tick)
    events = step(ana, give("Ben", amount=1), world, tick)                  # another person
    assert kinds(events) == ["cancelled", "started"] and ana.current == give("Ben", amount=1)
    events = step(ana, give("Ben", amount=2), world, tick)                  # another amount
    assert kinds(events) == ["cancelled", "started"] and ana.progress == tick
    assert ben.carrying.total() == 0 and items(world) == before             # the cancelled ones gave nothing
    print("give tests passed")

    print("all action tests passed")
