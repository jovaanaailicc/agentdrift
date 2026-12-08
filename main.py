# Run the simulation: python main.py

# If the run's database already has saved ticks, the run continues from the last one.

import sqlite3
import time
from collections import Counter
from pathlib import Path

from sim import brains, ai_brain
from sim import db, settings
from sim.action import Action, Decision
from sim.actions import CONTINUE, HOUSE, Event, needs_decision, step
from sim.display import show
from sim.world import World, create_world
from sim.llm import ModelUnavailable


def tick(world: World, conn: sqlite3.Connection) -> tuple[list[Decision], list[Event]]:
    # Advance the whole world by one tick. Returns the decisions made and what happened.
    seconds = settings.TICK_SECONDS
    now = world.clock.ticks
    decisions: list[Decision] = []
    events: list[Event] = []

    # 1. agents: needs change, then each one decides and acts
    for agent in world.agents:
        warm = world.hearth.burning and agent.place == HOUSE
        agent.update(seconds, fire_burning=warm)
        if needs_decision(agent, world):
            if settings.BRAIN == "ai":
                decision = ai_brain.decide(agent, world, conn)
            else:
                action = brains.decide(agent, world)
                decision = Decision(now, agent.name, action, decided_by="rules")
            decisions.append(decision)
            action = decision.action
        else:
            action = Action(CONTINUE)   # asleep between hourly checks: not a decision
        events.extend(step(agent, action, world, seconds))

    # 2. the world: bushes grow, crops grow, the fire burns
    for bush in world.bushes.values():
        bush.update(seconds)
    for plot in world.plots:
        plot.update(seconds)
    world.hearth.update(seconds)

    # 3. time moves on
    world.clock.advance()
    return decisions, events

def run_path(n: int) -> Path:
    return Path(settings.RUNS_DIR) / f"run{n}.db"


def latest_run_number() -> int:
    # The highest N among runs/runN.db, or 0 if there are no runs yet.
    numbers = []
    for path in Path(settings.RUNS_DIR).glob("run*.db"):
        rest = path.stem.removeprefix("run")     # "run12" -> "12"
        if rest.isdigit():                        # skip names like run_test.db
            numbers.append(int(rest))
    return max(numbers, default=0)


def open_run() -> tuple[sqlite3.Connection, World]:
    """Opens the db file for the run"""
    # Continue the newest run if it isn't finished, otherwise start the next one.
    n = latest_run_number()
    if n > 0:
        conn = db.connect(str(run_path(n)))
        world = db.load_world(conn)
        if world is not None and not world.clock.is_finished():
            print(f"Continuing run{n} from tick {world.clock.ticks} ({world.clock})")
            return conn, world
        conn.close()            # finished (or empty): leave it as it is

    n += 1
    conn = db.connect(str(run_path(n)))
    world = create_world()
    db.start_run(conn, world, name=f"run{n}", brain=settings.BRAIN)
    print(f"New run 'run{n}' in {run_path(n)}")
    return conn, world

def main() -> None:
    if settings.BRAIN not in ("rules", "ai"):
        raise ValueError(f"Unknown brain: {settings.BRAIN}")
    conn, world = open_run()
    counts: Counter[str] = Counter()
    saved_tick = world.clock.ticks
    ticks_per_frame = max(1, settings.SHOW_EVERY_SECONDS // settings.TICK_SECONDS)

    try:
        show(world)
        while not world.clock.is_finished():
            decisions, events = tick(world, conn)
            db.save_tick(conn, world, decisions, events)
            saved_tick = world.clock.ticks
            counts.update(event.kind for event in events)

            if settings.REAL_TIME:
                show(world)
                time.sleep(settings.TICK_SECONDS)
            elif world.clock.ticks % ticks_per_frame == 0:
                show(world)
                time.sleep(settings.SHOW_PAUSE)
    except KeyboardInterrupt:
        print(f"\nStopped. Saved up to tick {saved_tick}; run again to continue from there.")
        return
    except ModelUnavailable as error: 
        print(f"\nStopped. The model didn't answer for 10 minutes. Error: {type(error).__name__}: {error}. Saved up to tick {saved_tick}")
    finally:
        conn.close()

    show(world)
    print("\nFinished.", dict(counts))


if __name__ == "__main__":
    main()
