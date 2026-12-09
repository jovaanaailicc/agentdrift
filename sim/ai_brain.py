import sqlite3
from sim import brains, db
from sim.action import Decision
from sim.agent import Agent
from sim.world import World, create_world
from sim.prompts import rules_text, PERSONALITIES
from sim.db import Request
from sim.situation import notebook_text, situation
from sim.llm import call, Reply
from sim.answer import parse_answer
from dataclasses import replace


# never changes and saves rebuilding every time
RULES = rules_text()

def decide (agent: Agent, world: World, conn: sqlite3.Connection) -> Decision:
    request= Request(
        purpose="decide",
        agent=agent.name,
        tick=world.clock.ticks,
        system=[RULES, PERSONALITIES[agent.name]],
        # summary (empty until the summaries exist; empty parts are skipped), notebook, situation
        prompt=["", notebook_text(agent, world, conn), situation(agent, world, conn)]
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

    
if __name__ == "__main__":
    # No API: `call` is replaced by a fake. decide() looks the name up each time it
    # runs, so it uses the fake. The fake hands out prepared answers and keeps the requests.
    from sim.action import Action
    from sim.actions import CONTINUE
    from sim.llm import Reply

    INVALID_TEXT = "I think I will go pick some berries."       # no JSON: invalid
    VALID_TEXT = '{"action": "go", "target": "forest", "say": "Off to chop.", "reason": "Need wood."}'

    def reply(text: str) -> Reply:
        return Reply(text=text, input_tokens=0, output_tokens=0, cache_read_tokens=0,
                     cache_write_tokens=0, thinking_tokens=0, call_cost=0.0,
                     stop_reason="end_turn", seconds=0.0)

    def fake(*texts: str):
        answers = [reply(text) for text in texts]
        requests: list[Request] = []
        def fake_call(conn, request, max_tokens=0):
            requests.append(request)
            return answers.pop(0)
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

    print("all ai brain tests passed")