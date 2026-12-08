import sqlite3
from sim import brains
from sim.action import Decision
from sim.agent import Agent
from sim import world, db
from sim.world import World

def decide (agent: Agent, world: World, conn: sqlite3.Connection) -> Decision:
    action = brains.decide(agent, world)
    return Decision(
        tick= world.clock.ticks,
        agent= agent.name,
        action=action,
        decided_by="rules",
    )

if __name__ == "__main__":
    world = world.create_world()
    conn = db.connect(":memory:")
    decision = decide(world.agents[1], world, conn)
    assert isinstance(decision, Decision)
    assert decision.decided_by == "rules"
    assert decision.action == brains.decide(world.agents[1], world)
    print("all ai brain tests passed")