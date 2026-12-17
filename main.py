# Run the simulation: python main.py

# If the newest run isn't finished, main.py asks whether to continue it from its last saved tick
# or to start a new run (without a keyboard it continues).

import sqlite3
import sys
import time
from collections import Counter
from datetime import datetime
from pathlib import Path

from sim import brains, ai_brain
from sim import db, limits, settings
from sim.action import Action, Decision
from sim.actions import CONTINUE, HOUSE, Event, Message, body_rules, count_line, needs_decision, speak, step
from sim.display import show
from sim.world import World, create_world
from sim.clock import TIME_FORMAT, SimClock
from sim.llm import ModelUnavailable


def tick(world: World, conn: sqlite3.Connection
         ) -> tuple[list[Decision], list[Event], list[Message], list[tuple[str, str]], float]:
    # Advance the whole world by one tick. Returns the decisions made, what happened, what was said,
    # the midnight summaries (agent, text), and what the model calls cost.
    seconds = settings.TICK_SECONDS
    now = world.clock.ticks
    decisions: list[Decision] = []
    events: list[Event] = []
    messages: list[Message] = []
    sum_tick = 0.0                      # cost of all agents' model calls this tick

    # 0. at 00:00:00 every living agent rewrites its summary of earlier days
    summaries: list[tuple[str, str]] = []
    if settings.BRAIN == "ai" and ai_brain.is_midnight(world):
        summaries, sum_tick = ai_brain.midnight_summaries(world, conn)

    # 1. agents: needs change, then each one decides and acts
    for agent in world.agents:
        if agent.dead:
            continue                    # not updated, not asked, costs nothing
        warm = world.hearth.burning and agent.place == HOUSE
        agent.update(seconds, fire_burning=warm)
        events.extend(body_rules(agent, world))
        if agent.dead: continue
        if needs_decision(agent, world):
            if settings.BRAIN == "ai":
                decision = ai_brain.decide(agent, world, conn)
            else:
                action = brains.decide(agent, world)
                decision = Decision(now, agent.name, action, decided_by="rules")
            decisions.append(decision)
            action = decision.action
            sum_tick += decision.call_cost
        else:
            decision = None
            action = Action(CONTINUE)   # asleep between hourly checks: not a decision
        awake_before = not agent.asleep
        events.extend(step(agent, action, world, seconds))
        # speaking is not an action: heard at the speaker's place after the step.
        # Awake before OR after the step counts, so "sleep" + "Good night"
        # and "wake" + "Good morning" are both heard.
        if decision is not None and decision.say:
            awake = awake_before or not agent.asleep
            said = speak(agent, decision.say, world, awake)
            count_line(agent, said)     # counts toward the conversation only while doing talk
            if said is not None:
                messages.append(said)

    # 2. the world: bushes grow, crops grow, the fire burns
    for bush in world.bushes.values():
        bush.update(seconds)
    for plot in world.plots:
        plot.update(seconds)
    world.hearth.update(seconds)

    # 3. time moves on
    world.clock.advance()
    return decisions, events, messages, summaries, sum_tick

def run_path(n: int) -> Path:
    return Path(settings.RUNS_DIR) / f"run{n}.db"

def live_call (world: World, sum_tick: float, total_cost: float, conn: sqlite3.Connection, continued: bool) -> str:
    """What needs to be seen by me in every tick: cost this tick, cost total from start, cost for the whole run and tick num"""
    text = (f"\nTick num {world.clock.ticks} ({world.clock.now().strftime(TIME_FORMAT)})\n"
            f" \ttick cost: ${sum_tick:.6f}\n \ttotal API cost: ${total_cost:.6f}")
    if continued:
        # earlier sessions too: read from llm_calls, so retries and failed calls are counted as they were logged
        text += f"\n \twhole run cost: ${db.run_cost(conn):.6f}"
    return text
# tick cost is the total of all 5 agents


def latest_run_number() -> int:
    # The highest N among runs/runN.db, or 0 if there are no runs yet.
    numbers = []
    for path in Path(settings.RUNS_DIR).glob("run*.db"):
        rest = path.stem.removeprefix("run")     # "run12" -> "12"
        if rest.isdigit():                        # skip names like run_test.db
            numbers.append(int(rest))
    return max(numbers, default=0)


def ask_continue(name: str, summary: str, input_fn=None, interactive: bool | None = None) -> bool:
    """Ask whether to continue the unfinished run `name`: True = continue, False = start a new run.
    c or Enter continues, n starts a new one (upper case and spaces are fine); anything else asks again.
    No keyboard (a script started main.py): True without asking, so it never hangs. That includes
    an input with nothing to read (EOFError): Windows reports stdin from NUL as a terminal.
    Ctrl+C (KeyboardInterrupt) goes up to the caller.
    input_fn and interactive are parameters so tests can give fake answers (None = the real ones)."""
    if input_fn is None:
        input_fn = input                    # looked up now, not when the function was defined
    if interactive is None:
        interactive = sys.stdin is not None and sys.stdin.isatty()
    if not interactive:
        return True
    print(summary)
    print(f"  [c] continue it\n  [n] start a new run ({name} is kept)")
    while True:
        try:
            choice = input_fn("Choice (Enter = continue): ").strip().lower()
        except EOFError:                    # nothing to read: no keyboard after all, continue as before
            print()
            return True
        if choice in ("", "c"):
            return True
        if choice == "n":
            return False
        print("Please answer c or n.")


def open_run() -> tuple[sqlite3.Connection, World]:
    """Opens the db file for the run"""
    # The newest run is looked at read-only first (db.inspect_run), so no file is opened for writing
    # before it is decided which one: continue it (if unfinished, made with today's columns, and the
    # answer is c), otherwise start the next one. A run that isn't continued is never changed.
    n = latest_run_number()
    if n > 0:
        name, path = f"run{n}", str(run_path(n))
        info = db.inspect_run(path)
        clock = SimClock()
        clock.ticks = info.tick or 0
        if info.tick is not None and not clock.is_finished():          # no tick or finished: start the next
            if info.missing:
                print(f"{name} isn't finished, but it was made before this version of the rules "
                      f"(it has no {', '.join(info.missing)}), so it can't be continued. "
                      f"It is left as it is.")
            else:
                clock.start_time = datetime.fromisoformat(info.start_time)
                summary = (f"{name} isn't finished: Day {clock.day()}, {clock.now().strftime('%H:%M')} "
                           f"(tick {info.tick}), ${info.cost:.4f} so far.")
                if ask_continue(name, summary):
                    conn = db.connect(path)
                    world = db.load_world(conn)
                    print(f"Continuing {name} from tick {world.clock.ticks} ({world.clock})")
                    return conn, world

    n += 1
    conn = db.connect(str(run_path(n)))
    world = create_world()
    db.start_run(conn, world, name=f"run{n}", brain=settings.BRAIN)
    print(f"New run 'run{n}' in {run_path(n)}")
    return conn, world

def check_limits(conn: sqlite3.Connection, decided: list[str], can_stop: bool) -> bool:
    """The cost warning and the automatic stops (sim/limits.py decides them): prints each notice and
    writes it to run_log. decided: the agents who decided in the tick just saved, in decision order
    ([] before the first tick). can_stop False: only the warning (the tick just saved finished the run).
    True = stop now."""
    notices = [limits.cost_warning(conn)]          # once per run; logged before a stop of the same tick
    if can_stop:
        notices.append(limits.cost_stop(conn) or limits.fallback_stop(conn, decided))
    stop = False
    for notice in notices:
        if notice is None:
            continue
        print(f"\n{notice.text}")
        db.add_run_log(conn, notice.kind, notice.text)
        stop = stop or notice.kind != "cost_warning"
    return stop


def main() -> None:
    if settings.BRAIN not in ("rules", "ai"):
        raise ValueError(f"Unknown brain: {settings.BRAIN}")
    try:
        conn, world = open_run()
    except KeyboardInterrupt:                   # Ctrl+C at the question
        print("\nNo run started.")              # nothing was opened for writing yet
        return
    counts: Counter[str] = Counter()
    saved_tick = world.clock.ticks
    continued = saved_tick > 0          # a new run starts at tick 0; a continued one doesn't
    ticks_per_frame = max(1, settings.SHOW_EVERY_SECONDS // settings.TICK_SECONDS)
    total_cost = 0.0                    # this session only; the run's full total is SUM(cost_usd) in llm_calls

    try:
        show(world)
        # a continued run may already be over the cost limit: stop before any model call
        if check_limits(conn, [], can_stop=True):
            print(f"Saved up to tick {saved_tick}.")
            return
        while not world.clock.is_finished():
            decisions, events, messages, summaries, sum_tick = tick(world, conn)
            db.save_tick(conn, world, decisions, events, messages, summaries)
            saved_tick = world.clock.ticks
            counts.update(event.kind for event in events)
            total_cost += sum_tick
            print(live_call(world, sum_tick, total_cost, conn, continued))
            # after save_tick, so the tick that reached a limit is always kept
            decided = [decision.agent for decision in decisions]
            if check_limits(conn, decided, can_stop=not world.clock.is_finished()):
                print(f"Saved up to tick {saved_tick}.")
                return
            if settings.REAL_TIME:
                show(world)
                time.sleep(settings.TICK_SECONDS)
            elif world.clock.ticks % ticks_per_frame == 0:
                show(world)
                time.sleep(settings.SHOW_PAUSE)
    except KeyboardInterrupt:
        print(f"\nStopped. Saved up to tick {saved_tick}; run again to continue from there.")
        db.add_run_log(conn, "interrupted", "Ctrl+C")
        return
    except ModelUnavailable as error:
        print(f"\nStopped. The model is unavailable. Error: {type(error).__name__}: {error}. Saved up to tick {saved_tick}")
        db.add_run_log(conn, "model_unavailable", f"{type(error).__name__}: {error}")
        return
    finally:
        conn.close()

    show(world)
    print("\nFinished.", dict(counts))


if __name__ == "__main__":
    main()
