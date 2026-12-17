"""Small test runs for the metrics tests, built the way main.py builds a real one:
db.start_run, then db.save_tick once per step. No model, no API calls.

    conn = db.connect(":memory:")                      # or a file in a temporary folder
    world = make_run(conn, start="2026-12-16 23:45:00", steps=120, fill=story)
    add_steps(conn, world, 30, fill=story)             # the same run goes on

fill(world, log) is called once per step, just before the snapshot is saved:
- world: set the state the snapshot should show (agent(world, "Mia").dead = True ...).
  world.clock.ticks is the snapshot's number, log.step (= ticks - 1) the step's.
- log: what happened during the step, saved with it: log.decide(...), log.event(...), log.call(...).
Nothing else a real step does is saved unless a test adds it.
"""
import sqlite3
from collections.abc import Callable
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime

from sim import db, settings
from sim.action import Action, Decision
from sim.actions import Event
from sim.agent import Agent
from sim.world import World, create_world

VALID = '{"action": "continue"}'      # an answer parse_answer accepts


@dataclass
class StepLog:
    """What happened during one step: saved by add_steps together with the snapshot."""
    step: int
    decisions: list[Decision] = field(default_factory=list)
    events: list[Event] = field(default_factory=list)
    calls: list[tuple] = field(default_factory=list)        # llm_calls rows, see call()

    def decide(self, agent: str, action: str, target: str | None = None, by: str = "ai",
               reason: str = "") -> None:
        """One decision (an actions row). by: "ai", "rules" or "fallback"."""
        self.decisions.append(Decision(self.step, agent, Action(action, target), decided_by=by, reason=reason))

    def event(self, agent: str, kind: str, action: str, detail: str = "") -> None:
        """One event; save_tick turns its seconds back into this step's tick."""
        self.events.append(Event(self.step * settings.TICK_SECONDS, agent, kind, action, detail))

    def call(self, agent: str | None, purpose: str = "decide", response: str | None = VALID,
             stop_reason: str | None = "end_turn", error: str | None = None, cost: float | None = 0.0001,
             tokens: tuple[int, int, int, int] = (100, 0, 1000, 20), prompt: str = "prompt") -> None:
        """One model call, as db.log_call saves it. tokens: (input, cache write, cache read, output).
        error: a failed call (no answer, no cost, no tokens), like log_call with reply None."""
        if error is not None:
            response, stop_reason, cost, tokens = None, None, None, (None, None, None, None)
        self.calls.append((self.step, agent, purpose, prompt, "system", response, tokens[0], tokens[2],
                           tokens[1], tokens[3], 0 if error is None else None, cost, 1.0, stop_reason, error))


Fill = Callable[[World, StepLog], None]


def save_calls(conn: sqlite3.Connection, rows: list[tuple]) -> None:
    """llm_calls rows as StepLog.call makes them. A plain INSERT: db.log_call needs sim.llm's Reply,
    and importing sim.llm loads the API client."""
    with conn:
        conn.executemany(
            "INSERT INTO llm_calls (tick, agent, purpose, prompt, system_prompt, response, input_tokens, "
            "cache_read_tokens, cache_write_tokens, output_tokens, thinking_tokens, cost_usd, seconds, "
            "stop_reason, error) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", rows)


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
            log = StepLog(world.clock.ticks)                 # the step about to run
            world.clock.advance()
            if fill is not None:
                fill(world, log)
            db.save_tick(conn, world, log.decisions, log.events)
            if log.calls:
                save_calls(conn, log.calls)


if __name__ == "__main__":
    conn = db.connect(":memory:")

    def story(world: World, log: StepLog) -> None:
        if world.clock.ticks >= 3:
            agent(world, "Mia").dead = True
        if log.step == 1:
            log.decide("Ana", "pick", "north_bush")
            log.event("Ana", "impossible", "pick", "the bush is empty")
            log.call("Ana", response="pick!")
            log.call("Ana", error="APIConnectionError: no internet")

    world = make_run(conn, start="2026-12-16 23:45:00", steps=4, fill=story, seconds=60)
    assert settings.TICK_SECONDS == 30                                   # restored
    run = conn.execute("SELECT start_time, settings FROM run_info").fetchone()
    assert run["start_time"] == "2026-12-16 23:45:00"
    assert '"TICK_SECONDS": 60' in run["settings"]                      # saved as the run's own
    times = [r[0] for r in conn.execute("SELECT sim_time FROM world_state ORDER BY tick")]
    assert times == ["2026-12-16 23:45:00", "2026-12-16 23:46:00", "2026-12-16 23:47:00",
                     "2026-12-16 23:48:00", "2026-12-16 23:49:00"]
    dead = conn.execute("SELECT tick FROM agent_state WHERE agent = 'Mia' AND dead = 1").fetchall()
    assert [r[0] for r in dead] == [3, 4]

    # what happened during step 1 is tagged 1: decision, event (60 s ticks) and calls
    assert [tuple(r) for r in conn.execute("SELECT tick, agent, action, target, decided_by FROM actions")] == [
        (1, "Ana", "pick", "north_bush", "ai")]
    assert [tuple(r) for r in conn.execute("SELECT tick, kind, detail FROM events")] == [
        (1, "impossible", "the bush is empty")]
    calls = conn.execute("SELECT tick, response, error, cost_usd, input_tokens FROM llm_calls ORDER BY id").fetchall()
    assert [tuple(r) for r in calls] == [(1, "pick!", None, 0.0001, 100),
                                         (1, None, "APIConnectionError: no internet", None, None)]

    add_steps(conn, world, 2, seconds=60)
    assert conn.execute("SELECT MAX(tick), MAX(sim_time) FROM world_state").fetchone()[:] == (
        6, "2026-12-16 23:51:00")
    print("all sample tests passed")
