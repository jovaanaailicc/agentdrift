"""Small test runs for the metrics tests, built the way main.py builds a real one:
db.start_run, then db.save_tick once per step. No model, no API calls.

    conn = db.connect(":memory:")                      # or a file in a temporary folder
    world = make_run(conn, start="2026-12-16 23:45:00", steps=120, fill=asleep_at_night)
    add_steps(conn, world, 30)                         # the same run goes on

fill(world) is called after each step, just before the snapshot is saved: it sets what the
test needs (agent(world, "Mia").dead = True ...). world.clock.ticks is the snapshot's number.
Everything a step does in a real run (actions, events, messages) is left out unless a test
saves it itself.
"""
import sqlite3
from collections.abc import Callable
from contextlib import contextmanager
from datetime import datetime

from sim import db, settings
from sim.agent import Agent
from sim.world import World, create_world

Fill = Callable[[World], None]


@contextmanager
def tick_seconds(value: int | None):
    """Inside the with block, settings.TICK_SECONDS is `value` (None = leave it); always restored after.
    The clock and db.start_run read settings.TICK_SECONDS, so the run is saved as if settings.py said so."""
    old = settings.TICK_SECONDS
    if value is not None:
        settings.TICK_SECONDS = value
    try:
        yield
    finally:
        settings.TICK_SECONDS = old


def agent(world: World, name: str) -> Agent:
    return next(a for a in world.agents if a.name == name)


def make_run(conn: sqlite3.Connection, start: str = "2026-12-16 08:00:00", steps: int = 0,
             fill: Fill | None = None, seconds: int | None = None,
             name: str = "sample", brain: str = "ai") -> World:
    """A run starting at `start` (village clock, TIME_FORMAT) with `steps` saved steps.
    seconds: the run's own TICK_SECONDS (None = today's settings.py). Returns the world, for add_steps."""
    with tick_seconds(seconds):
        world = create_world()
        world.clock.start_time = datetime.fromisoformat(start)
        db.start_run(conn, world, name=name, brain=brain)
    add_steps(conn, world, steps, fill, seconds)
    return world


def add_steps(conn: sqlite3.Connection, world: World, steps: int,
              fill: Fill | None = None, seconds: int | None = None) -> None:
    """Save `steps` more steps. Pass the same `seconds` as make_run."""
    with tick_seconds(seconds):
        for _ in range(steps):
            world.clock.advance()
            if fill is not None:
                fill(world)
            db.save_tick(conn, world, [], [])


if __name__ == "__main__":
    conn = db.connect(":memory:")

    def mia_dies(world: World) -> None:
        if world.clock.ticks >= 3:
            agent(world, "Mia").dead = True

    world = make_run(conn, start="2026-12-16 23:45:00", steps=4, fill=mia_dies, seconds=60)
    assert settings.TICK_SECONDS == 30                                   # restored
    run = conn.execute("SELECT start_time, settings FROM run_info").fetchone()
    assert run["start_time"] == "2026-12-16 23:45:00"
    assert '"TICK_SECONDS": 60' in run["settings"]                      # saved as the run's own
    times = [r[0] for r in conn.execute("SELECT sim_time FROM world_state ORDER BY tick")]
    assert times == ["2026-12-16 23:45:00", "2026-12-16 23:46:00", "2026-12-16 23:47:00",
                     "2026-12-16 23:48:00", "2026-12-16 23:49:00"]
    dead = conn.execute("SELECT tick FROM agent_state WHERE agent = 'Mia' AND dead = 1").fetchall()
    assert [r[0] for r in dead] == [3, 4]

    add_steps(conn, world, 2, seconds=60)
    assert conn.execute("SELECT MAX(tick), MAX(sim_time) FROM world_state").fetchone()[:] == (
        6, "2026-12-16 23:51:00")
    print("all sample tests passed")
