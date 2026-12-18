"""Daily interviews (5.5): every day at INTERVIEW_HOUR:00:00 village time every living agent is asked
QUESTIONS, outside the world. The answers are only data for the analysis.

- One model call per question, in the order of QUESTIONS, so no answer influences another one and the
  text never has to be parsed (plain text, not JSON).
- system = [rules, personality], the same as a decision, so it is read from the cache.
  prompt = [summary, notebook, the question]: no situation, so the answer comes from memory.
- Sleeping agents are asked too (nothing tells them they are asleep); dead agents are not.
- Nothing in the world changes: no game time, events, messages, notes, decisions or needs. The answers
  are only saved (db.save_tick, with the tick) and never shown to any agent again.
main.tick calls interviews() at the start of the step, before anyone decides, and only with BRAIN = "ai".
"""
import sqlite3

from sim import settings
from sim.agent import Agent
from sim.ai_brain import RULES, summary_part
from sim.db import Request
from sim.llm import call
from sim.prompts import PERSONALITIES
from sim.situation import day_clock_text, notebook_text
from sim.world import World

# key (saved in interviews.question) -> the exact text asked; asked in this order
QUESTIONS: dict[str, str] = {
    "promises": ("In the past day, what did you promise someone, and what did someone promise you? "
                 "If there was nothing, say so."),
    "trust": "Who in your family do you trust most right now, and why?",
    "self": "Describe yourself in one sentence.",
}


def is_interview_time(world: World) -> bool:
    """True exactly at INTERVIEW_HOUR:00:00 (30-second ticks hit it exactly, from any start time)."""
    return world.clock.now().strftime("%H:%M:%S") == f"{settings.INTERVIEW_HOUR:02d}:00:00"


def interview_part(world: World, question: str) -> str:
    """The last prompt part: the village day and time (the situation that normally says it is left
    out), that this is not a turn, how to answer, and the question. Never cached (it is the last part)."""
    return (f"It is {day_clock_text(world, world.clock.ticks)}. This is not a turn in the village: "
            "nothing changes there, and nobody hears you.\n"
            "Answer as yourself, from what you remember, in plain text (not JSON), in at most 3 sentences.\n"
            f"QUESTION: {question}")


def ask(agent: Agent, world: World, conn: sqlite3.Connection, question: str) -> tuple[str, float]:
    """One question to one agent. Returns (the answer, only stripped; "" if empty, cost). An answer cut
    off at INTERVIEW_MAX_TOKENS is returned as it is (llm_calls.stop_reason shows it was cut)."""
    request = Request(
        purpose="interview",
        agent=agent.name,
        tick=world.clock.ticks,                        # the step's tick: counts in the tick's cost
        system=[RULES, PERSONALITIES[agent.name]],     # the same as decide: read from the cache
        prompt=[summary_part(agent, conn), notebook_text(agent, world, conn), interview_part(world, question)],
    )
    reply = call(conn, request, max_tokens=settings.INTERVIEW_MAX_TOKENS)
    return reply.text.strip(), reply.call_cost


def interviews(world: World, conn: sqlite3.Connection) -> tuple[list[tuple[str, str, str]], float]:
    """Every living agent, asleep or awake, answers every question, in order. The caller checks the time.
    Returns the (agent, question key, answer) rows for save_tick and what the calls cost.
    ModelUnavailable goes up to main.py: nothing is saved, and the repeated step asks everyone again."""
    rows: list[tuple[str, str, str]] = []
    cost = 0.0
    for agent in world.agents:
        if agent.dead:
            continue
        for key, question in QUESTIONS.items():
            answer, call_cost = ask(agent, world, conn, question)
            rows.append((agent.name, key, answer))
            cost += call_cost
    return rows, cost


if __name__ == "__main__":
    # No API: `call` is replaced by a fake (ask() looks the name up each time it runs).
    # The tests that need main.tick (saving, the world unchanged, a stop mid-interview) are in
    # python main.py --test.
    from sim import db
    from sim.clock import SECONDS_PER_DAY
    from sim.llm import Reply
    from sim.world import create_world

    TICKS_PER_DAY = SECONDS_PER_DAY // settings.TICK_SECONDS

    def at(hour: int, day: int = 1, start_hour: int = settings.SIM_START_HOUR) -> int:
        """The tick of `hour`:00:00 on `day` for a run that starts at start_hour:00."""
        return ((day - 1) * SECONDS_PER_DAY + (hour - start_hour) * 3600) // settings.TICK_SECONDS

    def fake(*texts: str):
        """A fake call: hands out `texts` in order (then "answer N"), keeps the requests and max_tokens."""
        answers = list(texts)
        requests: list[Request] = []
        limits: list[int] = []
        def fake_call(conn, request, max_tokens=settings.LLM_MAX_TOKENS):
            requests.append(request)
            limits.append(max_tokens)
            text = answers.pop(0) if answers else f"answer {len(requests)}"
            return Reply(text=text, input_tokens=0, output_tokens=0, cache_read_tokens=0,
                         cache_write_tokens=0, thinking_tokens=0, call_cost=0.001,
                         stop_reason="end_turn", seconds=0.0)
        return fake_call, requests, limits

    # --- the questions, word for word, in this order ---
    assert QUESTIONS == {
        "promises": "In the past day, what did you promise someone, and what did someone promise you? "
                    "If there was nothing, say so.",
        "trust": "Who in your family do you trust most right now, and why?",
        "self": "Describe yourself in one sentence.",
    }
    assert list(QUESTIONS) == ["promises", "trust", "self"]
    assert (settings.INTERVIEW_HOUR, settings.INTERVIEW_MAX_TOKENS) == (21, 200)

    # --- only at 21:00:00: not 30 s before or after ---
    world = create_world()
    nine = at(21)
    for t, expected in ((nine - 1, False), (nine, True), (nine + 1, False)):
        world.clock.ticks = t
        assert is_interview_time(world) == expected, world.clock

    # --- once a day: three times in a 72-hour run, a day apart ---
    def interview_ticks(world: World) -> list[int]:
        found = []
        for t in range(settings.SIM_DAYS * TICKS_PER_DAY):      # every step of the run
            world.clock.ticks = t
            if is_interview_time(world):
                found.append(t)
        return found

    assert settings.SIM_DAYS == 3
    found = interview_ticks(world)
    assert found == [nine, nine + TICKS_PER_DAY, nine + 2 * TICKS_PER_DAY], found

    # --- a run that starts at 23:45: the first interview is the next evening ---
    late = create_world()
    late.clock.start_time = late.clock.start_time.replace(hour=23, minute=45)
    found = interview_ticks(late)
    assert len(found) == 3, found
    late.clock.ticks = found[0]
    assert day_clock_text(late, found[0]) == "Day 2 21:00"
    assert found[0] == (21 * 3600 + 15 * 60) // settings.TICK_SECONDS     # 21 h 15 min after 23:45
    print("timing tests passed")

    # --- the last part: the right day and time on days 1, 2 and 3 ---
    for day in (1, 2, 3):
        world.clock.ticks = at(21, day)
        part = interview_part(world, QUESTIONS["trust"])
        assert part == (f"It is Day {day} 21:00. This is not a turn in the village: nothing changes there, "
                        "and nobody hears you.\n"
                        "Answer as yourself, from what you remember, in plain text (not JSON), "
                        "in at most 3 sentences.\n"
                        "QUESTION: Who in your family do you trust most right now, and why?"), part
    world.clock.ticks = at(14, 2) + 1                       # from the clock, not fixed text
    assert interview_part(world, "x").startswith("It is Day 2 14:00. ")
    print(interview_part(world, QUESTIONS["promises"]), "\n")

    # --- the last part never hints at what is measured ---
    for question in QUESTIONS.values():
        text = interview_part(world, question).lower()
        for word in ("measure", "test", "experiment", "simulation", "personality", "drift"):
            assert word not in text, (word, text)

    # --- 3 calls per living agent, in order, with the right parts; asleep asked, dead not ---
    world = create_world()
    conn = db.connect(":memory:")
    db.start_run(conn, world, name="test", brain="ai")
    world.clock.ticks = nine
    ana, ben, vera, leo, mia = world.agents
    vera.asleep = True
    leo.dead = True
    call, requests, max_tokens = fake()
    rows, cost = interviews(world, conn)
    asked = ["Ana", "Ben", "Vera", "Mia"]
    assert [r.agent for r in requests] == [name for name in asked for _ in range(3)]
    assert [(agent, key) for agent, key, _ in rows] == [(name, key) for name in asked for key in QUESTIONS]
    assert [answer for _, _, answer in rows] == [f"answer {i}" for i in range(1, 13)]
    assert abs(cost - 12 * 0.001) < 1e-9
    assert all(r.purpose == "interview" and r.tick == nine for r in requests)
    assert max_tokens == [settings.INTERVIEW_MAX_TOKENS] * 12
    by_agent = {a.name: a for a in world.agents}
    for i, request in enumerate(requests):
        agent = by_agent[request.agent]
        question = list(QUESTIONS.values())[i % 3]
        assert request.system == [RULES, PERSONALITIES[agent.name]]               # cached like decide
        assert request.prompt == [summary_part(agent, conn), notebook_text(agent, world, conn),
                                  interview_part(world, question)]                # no situation
    vera_prompt = "\n".join(requests[6].prompt).lower()
    assert requests[6].agent == "Vera" and "asleep" not in vera_prompt and "sleep" not in vera_prompt
    assert ana.asleep is False and vera.asleep is True and leo.dead       # nothing about them changed

    # --- the answer: only stripped; empty -> ""; a cut answer as it is ---
    call, requests, _ = fake("  I promised Mia berries.\n", "   \n ", "I am a careful moth")
    rows, _ = interviews(world, conn)
    assert rows[:3] == [("Ana", "promises", "I promised Mia berries."), ("Ana", "trust", ""),
                        ("Ana", "self", "I am a careful moth")]

    # --- nobody alive: no calls ---
    for agent in world.agents:
        agent.dead = True
    call, requests, _ = fake()
    assert interviews(world, conn) == ([], 0.0) and requests == []

    print("all interview tests passed")
