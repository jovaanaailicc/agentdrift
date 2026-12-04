"""SQLite storage: one database file per run.

Every tick is saved in one transaction, so after a crash the database always ends
at the last complete tick, and load_world() continues from exactly there.
"""
import json
import sqlite3
from datetime import datetime
from pathlib import Path

from sim import settings
from sim.action import Action, Decision
from sim.actions import Event
from sim.agent import Agent
from sim.clock import SimClock
from sim.map import WorldMap
from sim.resources import Bush, GardenPlot, Hearth, PlotState, Storage
from sim.world import World

SCHEMA = """
CREATE TABLE IF NOT EXISTS run_info (
    name        TEXT NOT NULL,
    brain       TEXT NOT NULL,      -- "rules" or "ai"
    start_time  TEXT NOT NULL,      -- sim clock start, ISO format
    created_at  TEXT NOT NULL,
    settings    TEXT NOT NULL       -- JSON copy of all settings used
);

CREATE TABLE IF NOT EXISTS agents (
    name        TEXT PRIMARY KEY,
    age         INTEGER NOT NULL,
    role        TEXT,               -- filled in step 4
    personality TEXT                -- filled in step 4
);

CREATE TABLE IF NOT EXISTS world_state (
    tick           INTEGER PRIMARY KEY,
    sim_time       TEXT NOT NULL,
    day            INTEGER NOT NULL,
    hearth_wood    INTEGER NOT NULL,
    hearth_burning INTEGER NOT NULL,   -- 0 or 1
    hearth_burn    INTEGER NOT NULL,
    storage        TEXT NOT NULL,      -- JSON {"berries": 5, ...}
    bushes         TEXT NOT NULL,      -- JSON {"north_bush": {"berries": 6, "growth": 0}, ...}
    plots          TEXT NOT NULL       -- JSON [{"state": "empty", "growth": 0, "crop": {}}, ...]
);

CREATE TABLE IF NOT EXISTS agent_state (
    tick           INTEGER NOT NULL,
    agent          TEXT NOT NULL,
    place          TEXT NOT NULL,
    hunger         REAL NOT NULL,
    energy         REAL NOT NULL,
    social         REAL NOT NULL,
    asleep         INTEGER NOT NULL,
    current_action TEXT,               -- NULL = doing nothing
    current_target TEXT,
    current_amount INTEGER,
    progress       INTEGER NOT NULL,
    duration       INTEGER NOT NULL,
    carrying       TEXT NOT NULL,      -- JSON
    PRIMARY KEY (tick, agent)
);

CREATE TABLE IF NOT EXISTS actions (     -- one row per decision
    id          INTEGER PRIMARY KEY,
    tick        INTEGER NOT NULL,
    agent       TEXT NOT NULL,
    action      TEXT NOT NULL,
    target      TEXT,
    amount      INTEGER NOT NULL,
    decided_by  TEXT NOT NULL,          -- "rules", "ai" or "fallback"
    reason      TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS events (      -- what happened because of decisions
    id      INTEGER PRIMARY KEY,
    tick    INTEGER NOT NULL,
    agent   TEXT NOT NULL,
    kind    TEXT NOT NULL,               -- started, finished, cancelled, impossible, waiting
    action  TEXT NOT NULL,
    detail  TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS messages (    -- step 4
    id        INTEGER PRIMARY KEY,
    tick      INTEGER NOT NULL,
    speaker   TEXT NOT NULL,
    listener  TEXT NOT NULL,
    text      TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS memories (    -- step 4
    id     INTEGER PRIMARY KEY,
    tick   INTEGER NOT NULL,
    agent  TEXT NOT NULL,
    kind   TEXT NOT NULL,                -- "day" or "summary"
    text   TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS interviews (  -- step 5
    id        INTEGER PRIMARY KEY,
    day       INTEGER NOT NULL,
    agent     TEXT NOT NULL,
    question  TEXT NOT NULL,
    answer    TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS llm_calls (   -- step 3
    id             INTEGER PRIMARY KEY,
    tick           INTEGER,
    agent          TEXT,
    purpose        TEXT NOT NULL,        -- "decide", "talk", "summary", "interview"
    prompt         TEXT NOT NULL,
    response       TEXT,
    input_tokens   INTEGER,
    cached_tokens  INTEGER,
    output_tokens  INTEGER,
    cost_usd       REAL,
    seconds        REAL,
    error          TEXT
);
"""


def connect(path: str) -> sqlite3.Connection:
    """Open (or create) the run's database and make sure all tables exist."""
    if path != ":memory:":
        Path(path).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row            # rows can be read by column name
    conn.execute("PRAGMA journal_mode = WAL")   # safe against crashes, fast commits
    conn.execute("PRAGMA synchronous = NORMAL")
    conn.executescript(SCHEMA)
    return conn


def settings_as_json() -> str:
    values = {name: value for name, value in vars(settings).items() if name.isupper()}
    return json.dumps(values, default=str)


def start_run(conn: sqlite3.Connection, world: World, name: str, brain: str) -> None:
    """Write the run's description and the family, then save tick 0."""
    with conn:
        conn.execute(
            "INSERT INTO run_info (name, brain, start_time, created_at, settings) VALUES (?, ?, ?, ?, ?)",
            (name, brain, world.clock.start_time.isoformat(), datetime.now().isoformat(), settings_as_json()),
        )
        conn.executemany(
            "INSERT INTO agents (name, age) VALUES (?, ?)",
            [(agent.name, agent.age) for agent in world.agents],
        )
    save_tick(conn, world, [], [])


def save_tick(conn: sqlite3.Connection, world: World,
              decisions: list[Decision], events: list[Event]) -> None:
    """Save the state after a tick plus what happened during it. All or nothing."""
    tick = world.clock.ticks
    hearth = world.hearth
    with conn:   # one transaction: commits at the end, rolls back on any error
        conn.execute(
            "INSERT INTO world_state VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                tick, world.clock.now().isoformat(), world.clock.day(),
                hearth.wood, int(hearth.burning), hearth.burn,
                json.dumps(world.storage.items),
                json.dumps({name: {"berries": b.berries, "growth": b.growth}
                            for name, b in world.bushes.items()}),
                json.dumps([{"state": p.state.value, "growth": p.growth, "crop": p.crop.items}
                            for p in world.plots]),
            ),
        )
        conn.executemany(
            "INSERT INTO agent_state VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [
                (
                    tick, a.name, a.place, a.hunger, a.energy, a.social, int(a.asleep),
                    a.current.name if a.current else None,
                    a.current.target if a.current else None,
                    a.current.amount if a.current else None,
                    a.progress, a.duration, json.dumps(a.carrying.items),
                )
                for a in world.agents
            ],
        )
        conn.executemany(
            "INSERT INTO actions (tick, agent, action, target, amount, decided_by, reason) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            [(d.tick, d.agent, d.action.name, d.action.target, d.action.amount, d.decided_by, d.reason)
             for d in decisions],
        )
        conn.executemany(
            "INSERT INTO events (tick, agent, kind, action, detail) VALUES (?, ?, ?, ?, ?)",
            [(e.seconds // settings.TICK_SECONDS, e.agent, e.kind, e.action, e.detail) for e in events],
        )


def load_world(conn: sqlite3.Connection) -> World | None:
    """Rebuild the world from the last saved tick, or None if nothing is saved yet."""
    row = conn.execute("SELECT * FROM world_state ORDER BY tick DESC LIMIT 1").fetchone()
    if row is None:
        return None
    tick = row["tick"]
    run = conn.execute("SELECT * FROM run_info").fetchone()

    clock = SimClock()
    clock.start_time = datetime.fromisoformat(run["start_time"])
    clock.ticks = tick

    bushes = {
        name: Bush(name, berries=b["berries"], growth=b["growth"])
        for name, b in json.loads(row["bushes"]).items()
    }
    plots = [
        GardenPlot(i, state=PlotState(p["state"]), growth=p["growth"], crop=Storage(items=p["crop"]))
        for i, p in enumerate(json.loads(row["plots"]))
    ]

    ages = {r["name"]: r["age"] for r in conn.execute("SELECT name, age FROM agents")}
    agents = []
    for a in conn.execute("SELECT * FROM agent_state WHERE tick = ? ORDER BY rowid", (tick,)):
        current = None
        if a["current_action"] is not None:
            current = Action(a["current_action"], a["current_target"], a["current_amount"])
        agents.append(Agent(
            name=a["agent"], age=ages[a["agent"]], place=a["place"],
            hunger=a["hunger"], energy=a["energy"], social=a["social"],
            asleep=bool(a["asleep"]),
            carrying=Storage(items=json.loads(a["carrying"]), capacity=settings.CARRY_MAX),
            current=current, progress=a["progress"], duration=a["duration"],
        ))

    return World(
        clock=clock,
        world_map=WorldMap(),
        storage=Storage(items=json.loads(row["storage"])),
        hearth=Hearth(wood=row["hearth_wood"], burning=bool(row["hearth_burning"]), burn=row["hearth_burn"]),
        bushes=bushes,
        plots=plots,
        agents=agents,
    )


if __name__ == "__main__":
    from sim.world import create_world

    conn = connect(":memory:")       # a temporary database that lives only in memory
    assert load_world(conn) is None  # nothing saved yet

    world = create_world()
    start_run(conn, world, name="test", brain="rules")

    # change things in every part of the world
    world.clock.advance()
    world.clock.advance()
    world.storage.add("berries", 7)
    world.hearth.wood = 5
    world.hearth.burn = 1200
    world.bushes["east_bush"].berries = 2
    world.bushes["east_bush"].growth = 900
    world.plots[1].plant()
    world.plots[1].growth = 3600
    ben = world.agents[1]
    ben.place = "forest"
    ben.hunger = 4.25
    ben.carrying.add("wood", 3)
    ben.current = Action("chop")
    ben.progress = 600
    ben.duration = 1800
    world.agents[4].asleep = True

    decision = Decision(tick=1, agent="Ben", action=Action("chop"), decided_by="rules")
    event = Event(seconds=30, agent="Ben", kind="started", action="chop", detail="1800 s")
    save_tick(conn, world, [decision], [event])

    loaded = load_world(conn)
    assert loaded is not None
    assert loaded.clock.ticks == 2
    assert loaded.clock.start_time == world.clock.start_time
    assert loaded.storage == world.storage
    assert loaded.hearth == world.hearth
    assert loaded.bushes == world.bushes
    assert loaded.plots == world.plots
    assert loaded.agents == world.agents          # every field of every agent
    print("loaded Ben:", loaded.agents[1])

    assert conn.execute("SELECT COUNT(*) FROM world_state").fetchone()[0] == 2   # tick 0 and tick 2
    assert conn.execute("SELECT COUNT(*) FROM agent_state").fetchone()[0] == 10
    assert conn.execute("SELECT decided_by FROM actions").fetchone()[0] == "rules"
    assert conn.execute("SELECT kind, tick FROM events").fetchone()[:] == ("started", 1)

    # saving the same tick twice is a bug, and the database refuses it
    try:
        save_tick(conn, world, [], [])
    except sqlite3.IntegrityError as error:
        print("duplicate tick refused:", error)
    else:
        raise AssertionError("saving tick 2 twice should fail")
    assert conn.execute("SELECT COUNT(*) FROM agent_state").fetchone()[0] == 10   # nothing half-saved

    print("all database tests passed")
