import sqlite3
from sim import brains, db, settings
from sim.action import Decision
from sim.agent import Agent
from sim.clock import SECONDS_PER_DAY
from sim.world import World, create_world
from sim.prompts import rules_text, PERSONALITIES
from sim.db import Request
from sim.situation import note_lines, notebook_text, situation
from sim.llm import call, Reply
from sim.answer import parse_answer
from dataclasses import replace


# never changes and saves rebuilding every time
RULES = rules_text()

def summary_part(agent: Agent, conn: sqlite3.Connection) -> str:
    """The first prompt part: the newest midnight summary, or "" before the first midnight
    (empty parts are skipped). Changes once a day, so it stays cached all day."""
    summary = db.latest_summary(conn, agent.name)
    return "SUMMARY OF EARLIER DAYS:\n" + summary if summary else ""

def decide (agent: Agent, world: World, conn: sqlite3.Connection) -> Decision:
    request= Request(
        purpose="decide",
        agent=agent.name,
        tick=world.clock.ticks,
        system=[RULES, PERSONALITIES[agent.name]],
        # summary, notebook, situation
        prompt=[summary_part(agent, conn), notebook_text(agent, world, conn), situation(agent, world, conn)]
    )
    reply = call(conn, request)
    cost = reply.call_cost
    answer = parse_answer(reply.text, reply.stop_reason)
    if answer.error is not None:
        note = f"Your last answer could not be read: {answer.error}. Answer with one JSON object."
        # the note goes into the situation (the last part), so it stays the only uncached part;
        # the parts before it (the summary, from 4.9) are kept as they are
        retry = replace(request, purpose= "decide-retry",
                        prompt=request.prompt[:-1] + [request.prompt[-1] + "\n\n" + note])
        reply = call(conn, retry)
        cost += reply.call_cost          # the retry is paid for too
        answer = parse_answer(reply.text, reply.stop_reason)
        if answer.error is not None:
            action = brains.decide(agent, world)
            return Decision(
                tick= world.clock.ticks,
                agent= agent.name,
                action=action,
                decided_by="fallback",
                reason=f"fallback: {answer.error}",
                call_cost=cost,
            )
    return Decision (
        tick= world.clock.ticks,
        agent= agent.name,
        action=answer.action,
        decided_by="ai",
        reason=answer.reason,
        say=answer.say,
        remember=answer.remember,
        important=answer.important,
        call_cost=cost,
    )


# --- the midnight summary ---

def is_midnight(world: World) -> bool:
    # The clock starts at 08:00:00 and moves in 30-second steps, so it hits 00:00:00 exactly.
    return world.clock.now().strftime("%H:%M:%S") == "00:00:00"

def summary_prompt(world: World, old: str, notes: list[tuple[int, str, bool]]) -> str:
    """One text: the old summary, all of the day's notes, and the request."""
    old_text = "YOUR SUMMARY OF EARLIER DAYS:\n" + old if old else "This is your first day."
    notes_text = ("YOUR NOTES FROM TODAY (oldest first):\n" + note_lines(world, notes)
                  if notes else "You wrote no notes today.")
    request = ("It is midnight. Write what you want to remember from your life so far, "
               "combining your old summary and today's notes. Write in the first person, "
               f"as plain text, at most {settings.SUMMARY_MAX_WORDS} words.")
    return "\n\n".join([old_text, notes_text, request])

def summarize(agent: Agent, world: World, conn: sqlite3.Connection) -> tuple[str | None, float]:
    """Ask the agent for its new summary. Returns (text, cost of all calls made).
    An answer cut off at SUMMARY_MAX_TOKENS is asked for once more, with the same request. The second
    answer is used even if it is cut off too: the next midnight's prompt has only that day's notes, so
    keeping the old summary would lose this whole day. If the second is empty, the first is used.
    text is None when there is no text at all, so the old summary is kept: an empty answer never erases it."""
    now = world.clock.ticks
    previous_midnight = now - SECONDS_PER_DAY // settings.TICK_SECONDS   # negative on the first day: all notes
    notes = db.notes_between(conn, agent.name, previous_midnight, now)
    request = Request(
        purpose="summary",
        agent=agent.name,
        tick=now,
        system=[RULES, PERSONALITIES[agent.name]],     # the same as decide: read from the cache
        prompt=[summary_prompt(world, db.latest_summary(conn, agent.name), notes)],
    )
    reply = call(conn, request, max_tokens=settings.SUMMARY_MAX_TOKENS)
    text = reply.text.strip()
    cost = reply.call_cost
    if reply.stop_reason == "max_tokens":
        print(f"{agent.name}'s summary was cut off: asking again")
        reply = call(conn, request, max_tokens=settings.SUMMARY_MAX_TOKENS)
        cost += reply.call_cost          # the second call is paid for too
        second = reply.text.strip()
        saved_cut_off = reply.stop_reason == "max_tokens" or not second   # an empty second: the first is used
        text = second or text
        if text and saved_cut_off:
            print(f"{agent.name}'s summary was cut off: saved cut off")
    return (text or None), cost

# the check if its midnight is now in main, so the function trusts its caller
def midnight_summaries(world: World, conn: sqlite3.Connection) -> tuple[list[tuple[str, str]], float]:
    """Called by main.tick at 00:00:00: every agent that isn't dead, asleep or awake,
    rewrites its summary. Returns the (agent, text) pairs for save_tick and their cost."""
    summaries: list[tuple[str, str]] = []
    cost = 0.0
    for agent in world.agents:
        if agent.dead:
            continue
        text, call_cost = summarize(agent, world, conn)
        cost += call_cost
        if text is not None:
            summaries.append((agent.name, text))
    return summaries, cost


if __name__ == "__main__":
    # No API: `call` is replaced by a fake. decide() looks the name up each time it
    # runs, so it uses the fake. The fake hands out prepared answers and keeps the requests.
    from sim.action import Action
    from sim.actions import CONTINUE
    from sim.llm import Reply

    INVALID_TEXT = "I think I will go pick some berries."       # no JSON: invalid
    VALID_TEXT = '{"action": "go", "target": "forest", "say": "Off to chop.", "reason": "Need wood."}'

    def reply(text: str, stop_reason: str = "end_turn", call_cost: float = 0.0) -> Reply:
        return Reply(text=text, input_tokens=0, output_tokens=0, cache_read_tokens=0,
                     cache_write_tokens=0, thinking_tokens=0, call_cost=call_cost,
                     stop_reason=stop_reason, seconds=0.0)

    def fake(*prepared: str | Reply):
        """prepared: the answers in order; a text alone is a normal answer that costs nothing.
        fake_call.limits: the max_tokens of every call."""
        answers = [reply(answer) if isinstance(answer, str) else answer for answer in prepared]
        requests: list[Request] = []
        def fake_call(conn, request, max_tokens=0):
            requests.append(request)
            fake_call.limits.append(max_tokens)
            return answers.pop(0)
        fake_call.limits = []
        return fake_call, requests

    world = create_world()
    conn = db.connect(":memory:")
    db.start_run(conn, world, name="test", brain="ai")
    ana = world.agents[0]

    # --- valid at once: one call, decided by the ai ---
    call, requests = fake(VALID_TEXT)
    decision = decide(ana, world, conn)
    assert decision.decided_by == "ai" and decision.action == Action("go", "forest")
    assert decision.say == "Off to chop." and decision.reason == "Need wood."
    assert len(requests) == 1 and requests[0].purpose == "decide"
    assert decision.remember == "" and decision.important is False      # left out: defaults

    # --- a note in the answer reaches the decision ---
    call, requests = fake('{"action": "rest", "remember": "Mia is tired.", "important": true}')
    decision = decide(ana, world, conn)
    assert decision.remember == "Mia is tired." and decision.important is True

    # --- invalid, then valid: the retry's prompt tells the model what was wrong ---
    call, requests = fake(INVALID_TEXT, VALID_TEXT)
    decision = decide(ana, world, conn)
    assert decision.decided_by == "ai" and decision.action == Action("go", "forest")
    assert len(requests) == 2 and requests[1].purpose == "decide-retry"
    assert "no JSON object found" in requests[1].prompt[-1]
    assert requests[1].prompt[-1].startswith(requests[0].prompt[-1])   # same situation, note added
    assert len(requests[1].prompt) == len(requests[0].prompt)          # no part lost or added

    # --- invalid twice: the rule brain chooses ---
    call, requests = fake(INVALID_TEXT, INVALID_TEXT)
    decision = decide(ana, world, conn)
    assert len(requests) == 2
    assert decision.decided_by == "fallback"
    assert decision.action == brains.decide(ana, world)
    assert decision.reason == "fallback: no JSON object found"
    print("fallback for an idle agent:", decision.action)

    # --- a busy agent's fallback is continue: the rule brain finishes what was started ---
    ana.current, ana.progress, ana.duration = Action("chop"), 600, 1800
    call, requests = fake(INVALID_TEXT, INVALID_TEXT)
    decision = decide(ana, world, conn)
    assert decision.decided_by == "fallback" and decision.action == Action(CONTINUE)

    # --- before the first midnight there is no summary: the first prompt part is empty ---
    assert requests[0].prompt[0] == ""

    # --- the midnight summary ---
    from sim.action import Decision as D
    from sim.clock import SECONDS_PER_DAY

    world = create_world()
    conn = db.connect(":memory:")
    db.start_run(conn, world, name="test", brain="ai")            # saves tick 0
    ana, ben, vera, leo, mia = world.agents
    leo.dead = True
    vera.asleep = True
    day = SECONDS_PER_DAY // settings.TICK_SECONDS                 # ticks per day
    midnight = (24 - settings.SIM_START_HOUR) * 3600 // settings.TICK_SECONDS

    def save_notes(at_tick: int, notes: list[tuple[int, str]]) -> None:
        # saves Ana's notes, written at the given ticks, as one saved tick
        world.clock.ticks = at_tick
        db.save_tick(conn, world, [D(t, "Ana", Action("rest"), decided_by="ai", remember=text)
                                   for t, text in notes], [])

    save_notes(10, [(9, "Day one: the fire went out.")])

    # only at 00:00:00 exactly, not 30 seconds before or after (main.tick checks this)
    for t in (midnight - 1, midnight + 1):
        world.clock.ticks = t
        assert not is_midnight(world)
    world.clock.ticks = midnight
    assert is_midnight(world) and world.clock.now().strftime("%H:%M:%S") == "00:00:00"

    # every living agent, asleep or awake, gets one; the dead don't
    call, requests = fake("I am Ana.", "I am Ben.", "I am Vera.", "I am Mia.")
    summaries, _ = midnight_summaries(world, conn)
    assert summaries == [("Ana", "I am Ana."), ("Ben", "I am Ben."), ("Vera", "I am Vera."), ("Mia", "I am Mia.")]
    assert [r.agent for r in requests] == ["Ana", "Ben", "Vera", "Mia"]
    assert all(r.purpose == "summary" and r.tick == midnight for r in requests)
    assert requests[0].system == [RULES, PERSONALITIES["Ana"]]    # the same as decide: cached
    first = requests[0].prompt[0]
    print(first, "\n")
    assert len(requests[0].prompt) == 1
    assert "This is your first day." in first and "Day one: the fire went out." in first
    assert f"at most {settings.SUMMARY_MAX_WORDS} words" in first
    assert "You wrote no notes today." in requests[1].prompt[0]   # Ben wrote nothing
    world.clock.ticks = midnight
    world.clock.advance()
    db.save_tick(conn, world, [], [], [], summaries)               # saved with the midnight tick
    assert db.latest_summary(conn, "Ana") == "I am Ana."
    assert db.latest_summary(conn, "Leo") == ""

    # next midnight: the old summary and ALL of the day's notes, even more than NOTES_RECENT;
    # notes from the day before are already in the old summary
    many = [(midnight + 10 + i, f"note {i}") for i in range(settings.NOTES_RECENT + 5)]
    save_notes(midnight + 100, many)
    world.clock.ticks = midnight + day
    assert is_midnight(world)
    call, requests = fake("   \n ", "Ben again.", "Vera again.", "Mia again.")   # Ana's answer is empty
    summaries, _ = midnight_summaries(world, conn)
    second = requests[0].prompt[0]
    assert "YOUR SUMMARY OF EARLIER DAYS:\nI am Ana." in second
    assert all(f"note {i}" in second for i in range(settings.NOTES_RECENT + 5))
    assert "Day one" not in second

    # an empty answer keeps the old summary
    assert summaries == [("Ben", "Ben again."), ("Vera", "Vera again."), ("Mia", "Mia again.")]
    world.clock.advance()
    db.save_tick(conn, world, [], [], [], summaries)
    assert db.latest_summary(conn, "Ana") == "I am Ana."
    assert db.latest_summary(conn, "Ben") == "Ben again."

    # --- a summary cut off at the token limit: asked once more, never a third time ---
    import contextlib
    import io
    import math

    def summary_of_ana(*prepared: str | Reply) -> tuple[str | None, float, int, str]:
        """Ana's midnight with these answers: (text, cost, number of calls, what was printed)."""
        global call                                                # summarize() uses the module's `call`
        call, requests = fake(*prepared, "never asked for")
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            text, cost = summarize(ana, world, conn)
        assert call.limits == [settings.SUMMARY_MAX_TOKENS] * len(requests)
        assert all(r == requests[0] and r.purpose == "summary" for r in requests)    # the same request
        return text, cost, len(requests), out.getvalue()

    CUT = "max_tokens"
    AGAIN = "Ana's summary was cut off: asking again\n"
    SAVED = "Ana's summary was cut off: saved cut off\n"

    # normal: one call
    assert summary_of_ana(reply("All of it.", call_cost=0.01)) == ("All of it.", 0.01, 1, "")
    # cut off, then normal: the second text, and both calls are paid for
    text, cost, calls, printed = summary_of_ana(reply("I remem", CUT, 0.02), reply("I remember.", call_cost=0.03))
    assert (text, calls, printed) == ("I remember.", 2, AGAIN) and math.isclose(cost, 0.05)
    # cut off twice: the second text is saved as it is
    text, cost, calls, printed = summary_of_ana(reply("I remem", CUT, 0.02), reply("I rem", CUT, 0.02))
    assert (text, calls, printed) == ("I rem", 2, AGAIN + SAVED) and math.isclose(cost, 0.04)
    # cut off, then empty: the first text
    text, cost, calls, printed = summary_of_ana(reply("I remem", CUT, 0.02), reply(" \n", call_cost=0.01))
    assert (text, calls, printed) == ("I remem", 2, AGAIN + SAVED) and math.isclose(cost, 0.03)
    # cut off with no text, twice: None. Empty but not cut off: None at once, not asked again
    assert summary_of_ana(reply("", CUT, 0.01), reply(" ", CUT, 0.01)) == (None, 0.02, 2, AGAIN)
    assert summary_of_ana(reply("  ", call_cost=0.01)) == (None, 0.01, 1, "")

    # ...and with None the saved old summary stays
    for agent in (ben, vera, mia):
        agent.dead = True                                          # only Ana is asked
    for prepared in ([reply("", CUT), reply("", CUT)], [""]):
        call, requests = fake(*prepared)
        summaries, _ = midnight_summaries(world, conn)
        assert summaries == [] and len(requests) == len(prepared)
        world.clock.advance()
        db.save_tick(conn, world, [], [], [], summaries)
        assert db.latest_summary(conn, "Ana") == "I am Ana."
    for agent in (ben, vera, mia):
        agent.dead = False

    # decide: the summary is the first prompt part
    call, requests = fake(VALID_TEXT)
    decide(ben, world, conn)
    assert requests[0].prompt[0] == "SUMMARY OF EARLIER DAYS:\nBen again."

    print("all ai brain tests passed")