# Run the simulation: python main.py
import time
from collections import Counter

from sim import settings
from sim.action import Action
from sim.actions import CONTINUE, HOUSE, Event, needs_decision, step
from sim.brains import decide
from sim.display import show
from sim.world import World, create_world


def tick(world: World) -> list[Event]:
    # Advance the whole world by one tick. Returns everything that happened.
    seconds = settings.TICK_SECONDS
    events: list[Event] = []

    # 1. agents: needs change, then each one decides and acts
    for agent in world.agents:
        warm = world.hearth.burning and agent.place == HOUSE
        agent.update(seconds, fire_burning=warm)
        decision = decide(agent, world) if needs_decision(agent, world) else Action(CONTINUE)
        events.extend(step(agent, decision, world, seconds))

    # 2. the world: bushes grow, crops grow, the fire burns
    for bush in world.bushes.values():
        bush.update(seconds)
    for plot in world.plots:
        plot.update(seconds)
    world.hearth.update(seconds)

    # 3. time moves on
    world.clock.advance()
    return events


def main() -> None:
    world = create_world()
    counts: Counter[str] = Counter()
    ticks_per_frame = max(1, settings.SHOW_EVERY_SECONDS // settings.TICK_SECONDS)

    show(world)
    while not world.clock.is_finished():
        for event in tick(world):
            counts[event.kind] += 1

        if settings.REAL_TIME:
            show(world)
            time.sleep(settings.TICK_SECONDS)
        elif world.clock.ticks % ticks_per_frame == 0:
            show(world)
            time.sleep(settings.SHOW_PAUSE)

    show(world)
    print("\nFinished.", dict(counts))


if __name__ == "__main__":
    main()
