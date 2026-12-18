# Run the simulation: python main.py

# If the newest run isn't finished, main.py asks whether to continue it from its last saved tick
# or to start a new run (without a keyboard it continues).

import sqlite3
import sys
import time
from collections import Counter
from datetime import datetime
from pathlib import Path

from sim import brains, ai_brain, interview
from sim import db, limits, settings
from sim.action import Action, Decision
from sim.actions import CONTINUE, HOUSE, Event, Message, body_rules, count_line, needs_decision, speak, step
from sim.display import show
from sim.world import World, create_world
from sim.clock import TIME_FORMAT, SimClock
from sim.llm import ModelUnavailable


def tick(world: World, conn: sqlite3.Connection
         ) -> tuple[list[Decision], list[Event], list[Message], list[tuple[str, str]],
                    list[tuple[str, str, str]], float]:
    # Advance the whole world by one tick. Returns the decisions made, what happened, what was said,
    # the midnight summaries (agent, text), the interview answers (agent, question, answer),
    # and what the model calls cost.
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

    # 0b. at 21:00:00 every living agent answers the interview questions, outside the world:
    # nothing changes, nobody hears it, and no agent ever sees it again (sim/interview.py)
    answers: list[tuple[str, str, str]] = []
    if settings.BRAIN == "ai" and interview.is_interview_time(world):
        answers, interview_cost = interview.interviews(world, conn)
        sum_tick += interview_cost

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
    return decisions, events, messages, summaries, answers, sum_tick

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


def interview_line(conn: sqlite3.Connection, step: int, answers: list[tuple[str, str, str]]) -> str:
    """The one terminal line after an interview step, never the answers: "interviews: 5 agents, $0.0018".
    The cost is read from llm_calls (every attempt of the step's interview calls)."""
    agents = len(dict.fromkeys(agent for agent, _, _ in answers))     # each name once
    return f"interviews: {agents} agents, ${db.purpose_cost(conn, step, 'interview'):.4f}"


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


def schedule_wait(start: float, steps_done: int, now: float, tick_seconds: float) -> tuple[float, float]:
    """The real-time schedule (REAL_TIME = True): step n+1 of this session is due at
    start + n * tick_seconds, whatever the steps before it took. Returns (wait, behind): the seconds to
    sleep until it is due, and how far past that moment `now` already is. Both are >= 0, at most one
    is > 0. Behind: no wait until it has caught up, so delays never add up.
    Plain numbers, no clock and no sleeping, so it can be tested."""
    due = start + steps_done * tick_seconds
    return max(0.0, due - now), max(0.0, now - due)


def main(now=None, sleep=None) -> None:
    """now and sleep: the clock and the pause of the real-time schedule. Tests give fakes
    (None = the real ones: time.monotonic and time.sleep)."""
    if now is None:
        now = time.monotonic                # looked up now, not when the function was defined
    if sleep is None:
        sleep = time.sleep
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
        # this session's schedule (REAL_TIME): a continued run starts a new one here, so it never
        # hurries through the time it was stopped
        start = now()
        steps = 0                           # steps done in this session
        while not world.clock.is_finished():
            decisions, events, messages, summaries, answers, sum_tick = tick(world, conn)
            db.save_tick(conn, world, decisions, events, messages, summaries, answers)
            saved_tick = world.clock.ticks
            steps += 1
            counts.update(event.kind for event in events)
            total_cost += sum_tick
            if settings.REAL_TIME:
                show(world)                 # first: it clears the screen, so the lines below stay visible
            print(live_call(world, sum_tick, total_cost, conn, continued))
            if answers:
                print(interview_line(conn, saved_tick - 1, answers))
            # after save_tick, so the tick that reached a limit is always kept
            decided = [decision.agent for decision in decisions]
            if check_limits(conn, decided, can_stop=not world.clock.is_finished()):
                print(f"Saved up to tick {saved_tick}.")
                return
            if settings.REAL_TIME:
                if not world.clock.is_finished():           # no wait after the last step
                    wait, behind = schedule_wait(start, steps, now(), settings.TICK_SECONDS)
                    if behind > settings.TICK_SECONDS:
                        print(f"behind schedule: {behind:.0f} s")
                    if wait > 0:
                        sleep(wait)         # Ctrl+C here: the step is already saved
            elif world.clock.ticks % ticks_per_frame == 0:
                show(world)
                sleep(settings.SHOW_PAUSE)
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


def _test() -> None:
    """python main.py --test: the interviews inside tick(), save_tick and open_run. No API: llm.call is
    replaced by a fake in ai_brain and in interview (both look `call` up each time they run). The fake
    logs every call to llm_calls like the real one, so the costs can be read back."""
    import contextlib
    import io
    import math
    import random
    import tempfile
    from sim.clock import SECONDS_PER_DAY
    from sim.display import CLEAR_SCREEN
    from sim.llm import Reply
    from sim.situation import ASLEEP_QUESTION, notebook_text, situation

    ticks_per_day = SECONDS_PER_DAY // settings.TICK_SECONDS
    nine = (21 - settings.SIM_START_HOUR) * 3600 // settings.TICK_SECONDS     # Day 1 21:00:00
    call_cost = 0.0001
    settings.BRAIN = "ai"

    class FakeModel:
        """Stands in for llm.call. Interview answers: the ones given, then "SECRET-<agent>-<n>", easy to
        search for. Decisions: talk + say + a note (asleep: continue). fail_on: that call raises
        ModelUnavailable, the way llm.call does after its retries."""
        def __init__(self, answers: tuple[str, ...] = (), fail_on: int | None = None):
            self.requests: list[db.Request] = []
            self.answers = list(answers)
            self.fail_on = fail_on

        def __call__(self, conn, request, max_tokens=settings.LLM_MAX_TOKENS):
            self.requests.append(request)
            if len(self.requests) == self.fail_on:
                db.log_call(conn, request, None, "APIConnectionError: no internet")
                raise ModelUnavailable("APIConnectionError after 10 attempt(s): no internet")
            if request.purpose == "interview":
                text = self.answers.pop(0) if self.answers else f"SECRET-{request.agent}-{len(self.requests)}"
            elif request.purpose == "summary":
                text = f"{request.agent}'s summary of the day."
            elif ASLEEP_QUESTION in request.prompt[-1]:
                text = '{"action": "continue"}'
            else:
                text = '{"action": "talk", "say": "Good evening.", "remember": "An evening at home."}'
            reply = Reply(text=text, input_tokens=0, output_tokens=0, cache_read_tokens=0,
                          cache_write_tokens=0, thinking_tokens=0, call_cost=call_cost,
                          stop_reason="end_turn", seconds=0.0)
            db.log_call(conn, request, reply, None)
            return reply

        def of(self, purpose: str) -> list[db.Request]:
            return [r for r in self.requests if r.purpose == purpose]

    def use(model: FakeModel) -> FakeModel:
        ai_brain.call = model
        interview.call = model
        return model

    def fresh(at_tick: int, start: datetime | None = None) -> tuple[World, sqlite3.Connection]:
        """A new run whose newest snapshot is at_tick (so load_world continues from there)."""
        world = create_world()
        if start is not None:
            world.clock.start_time = start
        conn = db.connect(":memory:")
        db.start_run(conn, world, name="test", brain="ai")
        world.clock.ticks = at_tick
        db.save_tick(conn, world, [], [])
        return world, conn

    def run(world: World, conn: sqlite3.Connection, steps: int) -> list[tuple[str, str, str]]:
        """`steps` steps like main(): tick, then save_tick. Returns every interview answer."""
        everything = []
        for _ in range(steps):
            decisions, events, messages, summaries, answers, _ = tick(world, conn)
            db.save_tick(conn, world, decisions, events, messages, summaries, answers)
            everything += answers
        return everything

    def interview_rows(conn: sqlite3.Connection) -> list[tuple]:
        return [tuple(r) for r in conn.execute(
            "SELECT tick, day, agent, question, answer FROM interviews ORDER BY id")]

    names = [name for name, _ in settings.FAMILY]
    in_order = [(name, key) for name in names for key in interview.QUESTIONS]

    # --- saved with the tick: the right tick and day, before anyone decides, an empty and a cut answer ---
    world, conn = fresh(nine)
    world.agents[2].asleep = True                           # Vera is asleep: asked all the same
    model = use(FakeModel(answers=("  I promised Leo a fire.\n", "  ", "I am a careful moth")))
    decisions, events, messages, summaries, answers, cost = tick(world, conn)
    assert model.requests[:15] == model.of("interview")    # the interview comes first
    assert [r.agent for r in model.of("interview")] == [name for name, _ in in_order]
    assert len(model.of("decide")) == 5                    # then everyone decides as usual
    assert math.isclose(cost, call_cost * 20)              # the interview counts in the tick's cost
    db.save_tick(conn, world, decisions, events, messages, summaries, answers)
    rows = interview_rows(conn)
    assert [(agent, key) for _, _, agent, key, _ in rows] == in_order
    assert all(t == nine and day == 1 for t, day, _, _, _ in rows), rows[0]
    assert rows[:3] == [(nine, 1, "Ana", "promises", "I promised Leo a fire."),
                        (nine, 1, "Ana", "trust", ""),                          # empty: ""
                        (nine, 1, "Ana", "self", "I am a careful moth")]        # cut: as it is
    assert interview_line(conn, nine, answers) == "interviews: 5 agents, $0.0015"
    # the cost counts in the run's limits too (read from llm_calls)
    assert math.isclose(db.run_cost(conn), call_cost * 20)

    # day 2 and day 3: the day column follows the clock
    for day in (2, 3):
        world, conn = fresh(nine + (day - 1) * ticks_per_day)
        use(FakeModel())
        run(world, conn, 1)
        assert {(t, d) for t, d, _, _, _ in interview_rows(conn)} == {(nine + (day - 1) * ticks_per_day, day)}
    print("saving tests passed")

    # --- not at 20:59:30 or 21:00:30, and only with BRAIN = "ai" ---
    world, conn = fresh(nine - 1)
    model = use(FakeModel())
    run(world, conn, 1)                                     # 20:59:30
    assert model.of("interview") == []
    model = use(FakeModel())
    run(world, conn, 1)                                     # 21:00:00
    assert len(model.of("interview")) == 15
    model = use(FakeModel())
    run(world, conn, 1)                                     # 21:00:30
    assert model.of("interview") == [] and len(interview_rows(conn)) == 15

    settings.BRAIN = "rules"
    world, conn = fresh(nine)
    model = use(FakeModel())
    assert run(world, conn, 1) == [] and model.requests == [] and interview_rows(conn) == []
    settings.BRAIN = "ai"

    # --- nobody alive: no calls, no rows, no line ---
    world, conn = fresh(nine)
    for agent in world.agents:
        agent.dead = True
    model = use(FakeModel())
    assert run(world, conn, 1) == [] and model.requests == [] and interview_rows(conn) == []

    # one dead agent: 3 calls for each of the other four
    world, conn = fresh(nine)
    world.agents[3].dead = True                             # Leo
    model = use(FakeModel())
    answers = run(world, conn, 1)
    assert [r.agent for r in model.of("interview")] == [n for n in names if n != "Leo" for _ in range(3)]
    assert interview_line(conn, nine, answers) == "interviews: 4 agents, $0.0012"
    print("timing tests passed")

    # --- the world is the same with and without the interview ---
    start = create_world().clock.start_time

    def play(with_interview: bool) -> tuple[World, sqlite3.Connection, FakeModel]:
        world, conn = fresh(nine - 2, start)
        world.agents[4].asleep = True                       # Mia asleep, like a real evening
        model = use(FakeModel())
        real = interview.is_interview_time
        if not with_interview:
            interview.is_interview_time = lambda world: False
        try:
            run(world, conn, 6)                             # 20:59:00 .. 21:01:30
        finally:
            interview.is_interview_time = real
        return world, conn, model

    with_world, with_conn, with_model = play(True)
    without_world, without_conn, without_model = play(False)
    assert len(with_model.of("interview")) == 15 and without_model.of("interview") == []
    assert (with_world.clock.ticks, with_world.clock.start_time) == \
           (without_world.clock.ticks, without_world.clock.start_time)        # SimClock has no ==
    for part in ("storage", "hearth", "bushes", "plots", "agents"):
        assert getattr(with_world, part) == getattr(without_world, part), part
    tables = {
        "world_state": "tick, sim_time, day, hearth_wood, hearth_burning, hearth_burn, storage, bushes, plots",
        "agent_state": "*",
        "actions": "tick, agent, action, target, amount, decided_by, reason, to_agent",
        "events": "tick, agent, kind, action, detail",
        "messages": "tick, speaker, listeners, text",
        "notes": "tick, agent, text, important",
        "memories": "tick, agent, kind, text",
    }
    for table, columns in tables.items():
        query = f"SELECT {columns} FROM {table} ORDER BY rowid"
        with_rows = [tuple(r) for r in with_conn.execute(query)]
        assert with_rows == [tuple(r) for r in without_conn.execute(query)], table
        assert with_rows or table == "memories", table        # the comparison isn't empty
    # every decision was asked with exactly the same prompt
    def asked(model: FakeModel) -> list[tuple]:
        return [(r.purpose, r.agent, r.tick, r.system, r.prompt) for r in model.requests
                if r.purpose != "interview"]
    assert asked(with_model) == asked(without_model)
    print("unchanged world tests passed")

    # --- no later prompt contains a question or an answer: situation, notebook, midnight summary ---
    midnight = (24 - settings.SIM_START_HOUR) * 3600 // settings.TICK_SECONDS
    use(with_model)                                         # play(False) left its own fake plugged in
    with_world.clock.ticks = midnight - 1                   # jump to 23:59:30 (nothing in between matters)
    run(with_world, with_conn, 3)                           # 23:59:30, 00:00:00 (summaries), 00:00:30
    assert len(with_model.of("summary")) == 5
    secret = [answer for _, _, _, _, answer in interview_rows(with_conn)]
    assert len(secret) == 15 and all(a.startswith("SECRET-") for a in secret)
    forbidden = ["SECRET-", "QUESTION:", "not a turn in the village"] + list(interview.QUESTIONS.values())
    later = [r for r in with_model.requests if r.purpose != "interview"]
    assert {r.purpose for r in later} == {"decide", "summary"}
    for request in later:
        text = "\n".join(request.system + request.prompt)
        assert not any(word in text for word in forbidden), (request.purpose, request.agent, request.tick)
    for agent in with_world.agents:                         # and as they are now
        text = situation(agent, with_world, with_conn) + notebook_text(agent, with_world, with_conn) \
               + ai_brain.summary_part(agent, with_conn)
        assert not any(word in text for word in forbidden), agent.name
    for table, column in (("notes", "text"), ("memories", "text"), ("messages", "text")):
        assert with_conn.execute(f"SELECT COUNT(*) FROM {table} WHERE {column} LIKE '%SECRET-%'").fetchone()[0] == 0
    print("no leak tests passed")

    # --- a stop after the 7th call saves nothing; the repeated step saves all 15 rows once ---
    world, conn = fresh(nine)
    use(FakeModel(fail_on=8))                               # 7 answers, then the model is gone
    try:
        tick(world, conn)
    except ModelUnavailable:
        pass
    else:
        raise AssertionError("the 8th call should have stopped the step")
    assert interview_rows(conn) == []
    assert conn.execute("SELECT MAX(tick) FROM world_state").fetchone()[0] == nine      # step not saved
    assert conn.execute("SELECT COUNT(*) FROM llm_calls WHERE purpose = 'interview'").fetchone()[0] == 8
    world = db.load_world(conn)                             # what python main.py does after a restart
    assert world.clock.ticks == nine
    model = use(FakeModel())
    answers = run(world, conn, 1)
    rows = interview_rows(conn)
    assert len(rows) == 15 and [(agent, key) for _, _, agent, key, _ in rows] == in_order
    assert len(set((agent, key) for _, _, agent, key, _ in rows)) == 15
    assert all(t == nine for t, _, _, _, _ in rows)
    # the line counts every interview call of the step: the 7 paid before the stop too (the 8th failed)
    assert interview_line(conn, nine, answers) == "interviews: 5 agents, $0.0022"
    print("stop and repeat tests passed")

    # --- a run file without interviews.tick isn't continued, and main.py says why ---
    real_dir = settings.RUNS_DIR
    with tempfile.TemporaryDirectory() as folder:
        settings.RUNS_DIR = folder
        try:
            old = db.connect(str(run_path(1)))
            db.start_run(old, create_world(), name="run1", brain="ai")
            old.execute("ALTER TABLE interviews DROP COLUMN tick")    # how the table looked before 5.5
            old.close()
            assert db.inspect_run(str(run_path(1))).missing == ["interviews.tick"]
            before = run_path(1).read_bytes()
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                conn, world = open_run()
            conn.close()
            printed = out.getvalue()
            print(printed.strip())
            assert ("run1 isn't finished, but it was made before this version of the rules "
                    "(it has no interviews.tick), so it can't be continued.") in printed
            assert "New run 'run2'" in printed and world.clock.ticks == 0
            assert run_path(1).read_bytes() == before                  # left as it is
            assert db.inspect_run(str(run_path(2))).missing == []      # a new file has the column
        finally:
            settings.RUNS_DIR = real_dir
    print("old run file tests passed")

    # --- the real-time schedule: plain numbers (schedule_wait), no clock and no waiting ---
    assert schedule_wait(0.0, 1, 7.0, 30) == (23.0, 0.0)       # calls took 7 s: wait 23 s
    assert schedule_wait(0.0, 1, 0.0, 30) == (30.0, 0.0)       # 0 s: wait 30 s
    assert schedule_wait(0.0, 1, 30.0, 30) == (0.0, 0.0)       # exactly 30 s: wait 0
    assert schedule_wait(0.0, 1, 50.0, 30) == (0.0, 20.0)      # 50 s: wait 0, never negative

    def simulate(call_times: list[float], start: float = 0.0) -> tuple[list[float], list[float]]:
        """Plays the schedule like main(): each step takes its call time, then waits (none after the
        last step). Returns when each step started and every wait."""
        t, starts, waits = start, [], []
        for n, call in enumerate(call_times, start=1):
            starts.append(t)
            t += call
            if n < len(call_times):
                wait, _ = schedule_wait(start, n, t, 30)
                assert wait >= 0
                waits.append(wait)
                t += wait
        return starts, waits

    # one slow step of 100 s, then 7 s steps: no waiting until it is back on schedule (step 5 ends at 128,
    # due at 150), then every step starts at a multiple of 30 s again
    starts, waits = simulate([100] + [7] * 10)
    assert starts[:5] == [0, 100, 107, 114, 121] and waits[:4] == [0, 0, 0, 0]
    assert waits[4:] == [22] + [23] * 5
    assert starts[5:] == [30 * n for n in range(5, 11)]
    # a whole run: 8640 steps of 2..15 s; the last step starts exactly 8639 * 30 s after the first
    rng = random.Random(42)
    starts, waits = simulate([rng.randint(2, 15) for _ in range(8640)], start=5000.0)
    assert starts[-1] - starts[0] == 8639 * 30 and len(waits) == 8639
    # a continued run: the schedule counts from its own start, whatever tick it continues from
    assert schedule_wait(123456.0, 1, 123463.0, 30) == (23.0, 0.0)
    print("schedule tests passed")

    # --- the real main() loop with a fake clock and a fake sleep (BRAIN = "rules": no model) ---
    class FakeTime:
        """time.monotonic and time.sleep for main(). The clock starts at 1000 s; every now() after the
        first adds the next call time (the step's model calls happened in between). sleep records the
        wait and moves the clock. stop_on: that sleep raises KeyboardInterrupt, as Ctrl+C in the wait."""
        def __init__(self, call_times: list[float], stop_on: int | None = None):
            self.t = 1000.0
            self.call_times = list(call_times)
            self.asked = 0
            self.waits: list[float] = []
            self.stop_on = stop_on

        def now(self) -> float:
            if self.asked > 0:
                self.t += self.call_times.pop(0)
            self.asked += 1
            return self.t

        def sleep(self, seconds: float) -> None:
            self.waits.append(seconds)
            if len(self.waits) == self.stop_on:
                raise KeyboardInterrupt
            self.t += seconds

    def run_main(fake: FakeTime) -> str:
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            main(now=fake.now, sleep=fake.sleep)
        return out.getvalue()

    last = settings.SIM_DAYS * SECONDS_PER_DAY // settings.TICK_SECONDS       # 8640

    def near_end() -> None:
        """runs/run1.db (in the temporary RUNS_DIR), 3 steps before the end."""
        world = create_world()
        conn = db.connect(str(run_path(1)))
        db.start_run(conn, world, name="run1", brain="rules")
        world.clock.ticks = last - 3
        db.save_tick(conn, world, [], [])
        conn.close()

    saved = (settings.REAL_TIME, settings.BRAIN, settings.RUNS_DIR, settings.SIM_DAYS, sys.stdin)
    try:
        settings.BRAIN = "rules"
        sys.stdin = io.StringIO()           # not a terminal: a continued run is continued without asking

        # A: a new run, REAL_TIME = True; 7 s, then 100 s, then 7 s steps; Ctrl+C in the 3rd wait
        settings.REAL_TIME = True
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
            settings.RUNS_DIR = folder
            fake = FakeTime([7, 100, 7, 7, 7, 7, 7], stop_on=3)
            printed = run_main(fake)
            # step 1 ends at 7: wait 23. Step 2 ends 70 s late, step 3 47 s late (both printed),
            # steps 4 and 5 are 24 s and 1 s late (not printed, no wait), steps 6 and 7 wait again.
            assert fake.waits == [23, 22, 23], fake.waits
            assert fake.call_times == []
            assert [line for line in printed.splitlines() if line.startswith("behind")] == \
                   ["behind schedule: 70 s", "behind schedule: 47 s"]
            assert "Stopped. Saved up to tick 7;" in printed
            conn = db.connect(str(run_path(1)))
            try:
                assert conn.execute("SELECT MAX(tick) FROM world_state").fetchone()[0] == 7
                assert [r[0] for r in conn.execute("SELECT kind FROM run_log")] == ["interrupted"]
            finally:
                conn.close()
            # step 3, in the middle of the run: the map (clear screen) comes before its cost lines,
            # and the behind line after them, with nothing clearing the screen in between
            step2, step3, step4 = (printed.index(f"Tick num {n} (") for n in (2, 3, 4))
            behind = printed.index("behind schedule: 47 s")
            assert printed.rfind(CLEAR_SCREEN, 0, step3) > step2
            assert step3 < behind < step4
            assert CLEAR_SCREEN not in printed[step3:behind]

        # B: continued 3 steps before the end, REAL_TIME = True: a new schedule, no wait after the last step
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
            settings.RUNS_DIR = folder
            near_end()
            fake = FakeTime([7, 12])
            printed = run_main(fake)
            assert f"Continuing run1 from tick {last - 3}" in printed
            assert fake.waits == [23, 18], fake.waits      # from this session's start, not from tick 0
            assert fake.call_times == [] and fake.asked == 3       # the start and after steps 1 and 2 only
            assert "behind" not in printed and "Finished." in printed

        # C: the same with REAL_TIME = False: no schedule, only the redraw pause, as before
        settings.REAL_TIME = False
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
            settings.RUNS_DIR = folder
            near_end()
            fake = FakeTime([])
            printed = run_main(fake)
            per_frame = max(1, settings.SHOW_EVERY_SECONDS // settings.TICK_SECONDS)
            pauses = [settings.SHOW_PAUSE for t in range(last - 2, last + 1) if t % per_frame == 0]
            assert fake.waits == pauses, fake.waits
            assert fake.asked == 1 and "behind" not in printed and "Finished." in printed
    finally:
        settings.REAL_TIME, settings.BRAIN, settings.RUNS_DIR, settings.SIM_DAYS, sys.stdin = saved
    print("real-time loop tests passed")

    print("all main tests passed")


if __name__ == "__main__":
    if "--test" in sys.argv[1:]:
        _test()
    else:
        main()
