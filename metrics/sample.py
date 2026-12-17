"""Small test runs for the metrics tests, built the way main.py builds a real one:
db.start_run, then db.save_tick once per step. No model, no API calls.

    conn = db.connect(":memory:")                      # or a file in a temporary folder
    world = make_run(conn, start="2026-12-16 23:45:00", steps=120, fill=story)
    add_steps(conn, world, 30, fill=story)             # the same run goes on

fill(world, log) is called once per step, just before the snapshot is saved:
- world: set the state the snapshot should show (agent(world, "Mia").dead = True ...).
  world.clock.ticks is the snapshot's number, log.step (= ticks - 1) the step's.
- log: what happened during the step, saved with it: log.decide(...), log.event(...), log.call(...),
  log.say(...).
Nothing else a real step does is saved unless a test adds it.

play(conn, world, steps, choose) instead runs the steps through the real rules, the way main.tick()
does without a model: needs change, body_rules(), then step() with the action choose() returns.
setup(world) in make_run changes the world before snapshot 0 is saved.
"""
import sqlite3
from collections.abc import Callable
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime

from sim import db, settings
from sim.action import Action, Decision
from sim.actions import CONTINUE, HOUSE, Event, Message, body_rules, needs_decision, step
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
    messages: list[Message] = field(default_factory=list)

    def decide(self, agent: str, action: str, target: str | None = None, by: str = "ai",
               reason: str = "", amount: int = 1, to: str | None = None) -> None:
        """One decision (an actions row). by: "ai", "rules" or "fallback"."""
        self.decisions.append(Decision(self.step, agent, Action(action, target, amount, to),
                                       decided_by=by, reason=reason))

    def say(self, agent: str, text: str, listeners: tuple[str, ...] = ()) -> None:
        """One line said during this step; listeners () = nobody heard it."""
        self.messages.append(Message(self.step, agent, list(listeners), text))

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
             name: str = "sample", brain: str = "ai",
             setup: Callable[[World], None] | None = None) -> World:
    """A run starting at `start` (village clock, TIME_FORMAT) with `steps` saved steps.
    seconds: the run's own TICK_SECONDS (None = today's settings.py). setup(world): changes the
    world before snapshot 0 is saved. Returns the world, for add_steps or play."""
    with tick_seconds(seconds):
        world = create_world()
        world.clock.start_time = datetime.fromisoformat(start)
        if setup is not None:
            setup(world)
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
            db.save_tick(conn, world, log.decisions, log.events, log.messages)
            if log.calls:
                save_calls(conn, log.calls)


# choose(world, agent, step) -> an Action, (Action, "fallback"), or None (= continue)
Choose = Callable[[World, Agent, int], Action | tuple[Action, str] | None]


def play(conn: sqlite3.Connection, world: World, steps: int, choose: Choose,
         seconds: int | None = None) -> None:
    """Run `steps` steps through the real rules, like main.tick() with a brain that is choose():
    every living agent's needs change, body_rules() (dying, collapsing), then, if the agent decides
    this step, step() with the chosen action; then bushes, plots and hearth; then the step is saved.
    A decision row is saved for every agent that decides (decided_by "ai", or the given one)."""
    with tick_seconds(seconds):
        for _ in range(steps):
            now = world.clock.ticks
            decisions: list[Decision] = []
            events: list[Event] = []
            for a in world.agents:
                if a.dead:
                    continue
                a.update(settings.TICK_SECONDS, fire_burning=world.hearth.burning and a.place == HOUSE)
                events.extend(body_rules(a, world))
                if a.dead:
                    continue
                action = Action(CONTINUE)
                if needs_decision(a, world):
                    chosen = choose(world, a, now)
                    by = "ai"
                    if isinstance(chosen, tuple):
                        chosen, by = chosen
                    if chosen is not None:
                        action = chosen
                    decisions.append(Decision(now, a.name, action, decided_by=by))
                events.extend(step(a, action, world, settings.TICK_SECONDS))
            for bush in world.bushes.values():
                bush.update(settings.TICK_SECONDS)
            for plot in world.plots:
                plot.update(settings.TICK_SECONDS)
            world.hearth.update(settings.TICK_SECONDS)
            world.clock.advance()
            db.save_tick(conn, world, decisions, events)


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

    # log.say: saved as messages, tagged with the step; () = nobody heard it
    conn = db.connect(":memory:")
    make_run(conn, steps=2, fill=lambda w, log: log.say("Ana", f"line {log.step}", ("Ben",) if log.step else ()))
    assert [tuple(r) for r in conn.execute("SELECT tick, speaker, listeners, text FROM messages ORDER BY id")] == [
        (0, "Ana", "[]", "line 0"), (1, "Ana", '["Ben"]', "line 1")]

    # setup + play: the real rules. Ana starts with 3 berries in hands (snapshot 0 shows them),
    # chooses store at step 0; 60 s at 30 s ticks: finished in step 1, the berries in storage at snapshot 2
    conn = db.connect(":memory:")
    world = make_run(conn, setup=lambda w: agent(w, "Ana").carrying.add("berries", 3))
    assert '"berries": 3' in conn.execute("SELECT carrying FROM agent_state WHERE tick = 0 AND agent = 'Ana'").fetchone()[0]

    def store_once(world: World, a: Agent, step_number: int):
        if a.name == "Ana" and step_number == 0:
            return Action("store", "berries", 3)
        if a.name == "Ben" and step_number == 0:
            return Action("rest"), "fallback"
        return None

    play(conn, world, 3, store_once)
    rows = [tuple(r) for r in conn.execute("SELECT tick, agent, kind, action FROM events WHERE agent = 'Ana' ORDER BY id")]
    assert rows[:2] == [(0, "Ana", "started", "store"), (1, "Ana", "finished", "store")], rows
    storage = [r[0] for r in conn.execute("SELECT storage FROM world_state ORDER BY tick")]
    assert '"berries"' not in storage[1] and '"berries": 3' in storage[2], storage
    by = dict(conn.execute("SELECT agent, decided_by FROM actions WHERE tick = 0").fetchall())
    assert by["Ana"] == "ai" and by["Ben"] == "fallback" and len(by) == 5     # everyone awake decides
    assert conn.execute("SELECT COUNT(*) FROM actions").fetchone()[0] == 15
    print("all sample tests passed")
