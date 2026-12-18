"""SQLite storage: one database file per run.

Every tick is saved in one transaction, so after a crash the database always ends
at the last complete tick, and load_world() continues from exactly there.

How ticks are numbered: a tick is the step from clock tick N to N+1.
- world_state / agent_state rows are snapshots taken AFTER the step, so they get N+1
  ("the world as it is at tick N+1"). Tick 0 is the starting state.
- actions / events / messages / llm_calls happen DURING the step, so they get N
  (the time they started). So the last saved snapshot is always one higher than
  the last action: snapshot 24 is the result of the actions at tick 23.
"""
import json
import sqlite3
import subprocess
from datetime import datetime
from pathlib import Path
from dataclasses import dataclass

from sim import settings
from sim.action import Action, Decision
from sim.actions import Event, Message
from sim.agent import Agent
from sim.clock import TIME_FORMAT, SimClock
from sim.map import WorldMap
from sim.prompts import PERSONALITIES
from sim.resources import Bush, GardenPlot, Hearth, PlotState, Storage
from sim.world import World

# a fix for circular import: db imports llm and llm imports db  
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from sim.llm import Reply

SCHEMA = """
CREATE TABLE IF NOT EXISTS run_info (
    name        TEXT NOT NULL,
    brain       TEXT NOT NULL,      -- "rules" or "ai"
    start_time  TEXT NOT NULL,      -- sim clock start, "2026-12-09 08:00:00"
    created_at  TEXT NOT NULL,      -- real time the run was made, same format
    settings    TEXT NOT NULL,      -- JSON copy of all settings used
    code_version TEXT NOT NULL      -- git commit, e.g. "3c07eb3", "3c07eb3+changes" or "unknown"
);

CREATE TABLE IF NOT EXISTS run_comments (   -- my own notes about the run, see sim/comment.py
    created_at  TEXT NOT NULL,      -- real time, same format as run_info.created_at
    text        TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS agents (
    name        TEXT PRIMARY KEY,
    age         INTEGER NOT NULL,
    role        TEXT,               -- filled in step 4
    personality TEXT                -- the text from prompts.PERSONALITIES used in this run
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
    plots          TEXT NOT NULL,      -- JSON [{"state": "empty", "growth": 0, "crop": {}}, ...]
    saved_at       TEXT NOT NULL       -- real local time the tick was saved, same format as run_info.created_at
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
    dead           INTEGER NOT NULL,   -- 0 or 1
    starving       INTEGER NOT NULL,   -- seconds at hunger 10 so far
    talk_lines     INTEGER NOT NULL,   -- lines said during the current talk
    current_to     TEXT,               -- give only: who gets the items ("to" is an SQL keyword)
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
    reason      TEXT NOT NULL DEFAULT '',
    to_agent    TEXT                    -- give only: who gets the items; NULL for every other action
);

CREATE TABLE IF NOT EXISTS events (      -- what happened because of decisions
    id      INTEGER PRIMARY KEY,
    tick    INTEGER NOT NULL,
    agent   TEXT NOT NULL,
    kind    TEXT NOT NULL,               -- started, finished, cancelled, impossible, waiting
    action  TEXT NOT NULL,
    detail  TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS messages (    -- one row per line said
    id        INTEGER PRIMARY KEY,
    tick      INTEGER NOT NULL,
    speaker   TEXT NOT NULL,
    listeners TEXT NOT NULL,             -- JSON ["Ana", "Ben"]; [] = nobody heard it
    text      TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS memories (    -- kind "summary": rewritten by each agent at midnight
    id     INTEGER PRIMARY KEY,
    tick   INTEGER NOT NULL,             -- the midnight tick it was written at
    agent  TEXT NOT NULL,
    kind   TEXT NOT NULL,                -- "day" or "summary"
    text   TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS notes (
    id         INTEGER PRIMARY KEY,
    tick       INTEGER NOT NULL,
    agent      TEXT NOT NULL,
    text       TEXT NOT NULL,
    important  INTEGER NOT NULL DEFAULT 0   -- 0 or 1
);

CREATE TABLE IF NOT EXISTS interviews (  -- 5.5: one row per question, saved with the tick (sim/interview.py)
    id        INTEGER PRIMARY KEY,
    tick      INTEGER NOT NULL,             -- the step it was asked in (21:00:00), like actions
    day       INTEGER NOT NULL,             -- SimClock.day() of that step
    agent     TEXT NOT NULL,
    question  TEXT NOT NULL,                -- a key of interview.QUESTIONS: promises, trust, self
    answer    TEXT NOT NULL                 -- as the model gave it, only stripped; "" if empty
);

CREATE TABLE IF NOT EXISTS llm_calls (   -- step 3
    id                  INTEGER PRIMARY KEY,
    tick                INTEGER,
    agent               TEXT,
    purpose             TEXT NOT NULL,        -- "decide", "talk", "summary", "interview"
    prompt              TEXT NOT NULL,
    system_prompt       TEXT NOT NULL,
    response            TEXT,
    input_tokens        INTEGER,
    cache_read_tokens   INTEGER,
    cache_write_tokens  INTEGER,
    output_tokens       INTEGER,
    thinking_tokens     INTEGER,
    cost_usd            REAL,
    seconds             REAL,
    stop_reason         TEXT,
    error               TEXT
);

CREATE TABLE IF NOT EXISTS run_log (     -- step 5.4: warnings and why main.py stopped, see add_run_log
    id          INTEGER PRIMARY KEY,
    tick        INTEGER,                 -- the newest saved snapshot when it was written
    created_at  TEXT NOT NULL,           -- real local time, same format as run_info.created_at
    kind        TEXT NOT NULL,           -- one of RUN_LOG_KINDS
    detail      TEXT NOT NULL DEFAULT ''
);

-- The page's queries (sim/view.py: cost, tokens, errors, hours) read only these columns. The index
-- holds a copy of them, so SQLite answers from it ("covering index") and never reads the table
-- rows, where every stored prompt would have to be skipped (about 150 ms per query by day 3).
-- The older, smaller index is dropped first, so a run file made before gets the new one
-- the next time main.py opens it (the server only reads and never runs this script).
DROP INDEX IF EXISTS llm_calls_by_tick;
CREATE INDEX IF NOT EXISTS llm_calls_for_view ON llm_calls (
    tick, cost_usd, error, purpose, agent,
    input_tokens, cache_read_tokens, cache_write_tokens, output_tokens
);
"""


# what run_log.kind can be: the cost warning, the two automatic stops (sim/limits.py decides them),
# and the two other ways main.py stops before the run is finished
RUN_LOG_KINDS = ("cost_warning", "cost_stop", "fallback_stop", "model_unavailable", "interrupted")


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


def code_version() -> str:
    """The git commit the code is on, e.g. "3c07eb3"; "3c07eb3+changes" if there are
    uncommitted changes; "unknown" if git can't tell (not installed, not a repository)."""
    project = Path(__file__).resolve().parent.parent      # ask git about this project, wherever we run from
    try:
        commit = subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=project,
                                capture_output=True, text=True, check=True).stdout.strip()
        changes = subprocess.run(["git", "status", "--porcelain"], cwd=project,
                                 capture_output=True, text=True, check=True).stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        return "unknown"
    if not commit:
        return "unknown"
    return f"{commit}+changes" if changes else commit


def start_run(conn: sqlite3.Connection, world: World, name: str, brain: str) -> None:
    """Write the run's description and the family, then save tick 0."""
    with conn:
        conn.execute(
            "INSERT INTO run_info (name, brain, start_time, created_at, settings, code_version) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (name, brain, world.clock.start_time.strftime(TIME_FORMAT), datetime.now().strftime(TIME_FORMAT),
             settings_as_json(), code_version()),
        )
        conn.executemany(
            "INSERT INTO agents (name, age, personality) VALUES (?, ?, ?)",
            [(agent.name, agent.age, PERSONALITIES[agent.name]) for agent in world.agents],
        )
    save_tick(conn, world, [], [])


def save_tick(conn: sqlite3.Connection, world: World,
              decisions: list[Decision], events: list[Event],
              messages: list[Message] | None = None,
              summaries: list[tuple[str, str]] | None = None,
              interviews: list[tuple[str, str, str]] | None = None) -> None:
    """Save the state after a tick plus what happened during it. All or nothing.
    summaries: (agent, text) pairs written at midnight, at the start of this step.
    interviews: (agent, question key, answer) rows asked at the start of this step (sim/interview.py);
    saved in the same transaction, so a step stopped halfway is done again whole: never half, never twice."""
    tick = world.clock.ticks
    step_clock = SimClock()                 # the clock of the step just done (tick - 1), for its day
    step_clock.start_time, step_clock.ticks = world.clock.start_time, tick - 1
    hearth = world.hearth
    with conn:   # one transaction: commits at the end, rolls back on any error
        conn.execute(
            "INSERT INTO world_state VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                tick, world.clock.now().strftime(TIME_FORMAT), world.clock.day(),
                hearth.wood, int(hearth.burning), hearth.burn,
                json.dumps(world.storage.items),
                json.dumps({name: {"berries": b.berries, "growth": b.growth}
                            for name, b in world.bushes.items()}),
                json.dumps([{"state": p.state.value, "growth": p.growth, "crop": p.crop.items}
                            for p in world.plots]),
                datetime.now().strftime(TIME_FORMAT),   # real time: tells a live run from a dead one
            ),
        )
        conn.executemany(
            "INSERT INTO agent_state VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [
                (
                    tick, a.name, a.place, a.hunger, a.energy, a.social, int(a.asleep),
                    a.current.name if a.current else None,
                    a.current.target if a.current else None,
                    a.current.amount if a.current else None,
                    a.progress, a.duration, json.dumps(a.carrying.items),
                    int(a.dead), a.starving, a.talk_lines,
                    a.current.to if a.current else None,
                )
                for a in world.agents
            ],
        )
        conn.executemany(
            "INSERT INTO actions (tick, agent, action, target, amount, decided_by, reason, to_agent) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            [(d.tick, d.agent, d.action.name, d.action.target, d.action.amount, d.decided_by, d.reason,
              d.action.to)
             for d in decisions],
        )
        conn.executemany(
            "INSERT INTO events (tick, agent, kind, action, detail) VALUES (?, ?, ?, ?, ?)",
            [(e.seconds // settings.TICK_SECONDS, e.agent, e.kind, e.action, e.detail) for e in events],
        )
        conn.executemany(
            "INSERT INTO messages (tick, speaker, listeners, text) VALUES (?, ?, ?, ?)",
            [(m.tick, m.speaker, json.dumps(m.listeners), m.text) for m in (messages or [])],
        )
        conn.executemany(
            "INSERT INTO memories (tick, agent, kind, text) VALUES (?, ?, 'summary', ?)",
            [(tick - 1, agent, text) for agent, text in (summaries or [])],   # written during step N
        )
        conn.executemany(
            "INSERT INTO interviews (tick, day, agent, question, answer) VALUES (?, ?, ?, ?, ?)",
            [(tick - 1, step_clock.day(), agent, question, answer)
             for agent, question, answer in (interviews or [])],
        )
        notes = [(d, d.remember.strip()[:settings.NOTE_MAX_CHARS]) for d in decisions]
        conn.executemany(
            "INSERT INTO notes (tick, agent, text, important) VALUES (?, ?, ?, ?)",
            [(d.tick, d.agent, text, int(d.important)) for d, text in notes if text],
        )


def notebook(conn: sqlite3.Connection, agent_name: str) -> list[tuple[int, str, bool]]:
    """What this agent sees of their notebook, oldest first, as (tick, text, important):
    the newest NOTES_RECENT notes, plus up to NOTES_IMPORTANT important notes older
    than those (the newest of them)."""
    recent = conn.execute(
        "SELECT id, tick, text, important FROM notes WHERE agent = ? "
        "ORDER BY id DESC LIMIT ?",                     # newest first, so LIMIT keeps the newest
        (agent_name, settings.NOTES_RECENT),
    ).fetchall()
    oldest_recent = recent[-1]["id"] if recent else 0
    older_important = conn.execute(
        "SELECT id, tick, text, important FROM notes "
        "WHERE agent = ? AND important = 1 AND id < ? "
        "ORDER BY id DESC LIMIT ?",
        (agent_name, oldest_recent, settings.NOTES_IMPORTANT),
    ).fetchall()
    rows = recent + older_important                     # newest first, all the way down
    rows.reverse()                                      # ...then turn them around: oldest first
    return [(row["tick"], row["text"], bool(row["important"])) for row in rows]


def notes_between(conn: sqlite3.Connection, agent_name: str,
                  from_tick: int, to_tick: int) -> list[tuple[int, str, bool]]:
    """All of this agent's notes with from_tick <= tick <= to_tick, oldest first,
    as (tick, text, important). No limit: the midnight summary reads the whole day."""
    rows = conn.execute(
        "SELECT tick, text, important FROM notes "
        "WHERE agent = ? AND tick >= ? AND tick <= ? ORDER BY id",
        (agent_name, from_tick, to_tick),
    ).fetchall()
    return [(row["tick"], row["text"], bool(row["important"])) for row in rows]


def latest_summary(conn: sqlite3.Connection, agent_name: str) -> str:
    """The agent's newest midnight summary, or "" before the first midnight."""
    row = conn.execute(
        "SELECT text FROM memories WHERE agent = ? AND kind = 'summary' "
        "ORDER BY id DESC LIMIT 1",
        (agent_name,),
    ).fetchone()
    return row["text"] if row else ""


def recent_heard(conn: sqlite3.Connection, agent_name: str, tick: int) -> list[tuple[str, int, str]]:
    """What this agent heard in the last HEARD_WINDOW_SECONDS before `tick` (included):
    the newest HEARD_MAX_LINES lines, oldest first, as (speaker, tick, text)."""
    window_ticks = settings.HEARD_WINDOW_SECONDS // settings.TICK_SECONDS
    rows = conn.execute(
        "SELECT speaker, tick, text FROM messages "
        "WHERE EXISTS (SELECT 1 FROM json_each(messages.listeners) WHERE value = ?) "   # listeners contains her
        "AND tick > ? AND tick <= ? "
        "ORDER BY tick DESC, id DESC LIMIT ?",          # newest first, so LIMIT keeps the newest
        (agent_name, tick - window_ticks, tick, settings.HEARD_MAX_LINES),
    ).fetchall()
    rows.reverse()                                      # ...then turn them around: oldest first
    return [(row["speaker"], row["tick"], row["text"]) for row in rows]


def run_cost(conn: sqlite3.Connection) -> float:
    """What every model call of this run has cost so far, in USD (failed calls count 0)."""
    return conn.execute("SELECT COALESCE(SUM(cost_usd), 0) FROM llm_calls").fetchone()[0]


def purpose_cost(conn: sqlite3.Connection, tick: int, purpose: str) -> float:
    """What the model calls with this purpose in step `tick` cost, in USD (every attempt logged,
    also from an earlier session that stopped in the middle of the same step)."""
    return conn.execute("SELECT COALESCE(SUM(cost_usd), 0) FROM llm_calls WHERE tick = ? AND purpose = ?",
                        (tick, purpose)).fetchone()[0]


def add_run_log(conn: sqlite3.Connection, kind: str, detail: str = "") -> None:
    """Add one run_log row in its own transaction. Its tick is the newest saved snapshot
    (NULL if nothing is saved yet), so it describes the run as it is saved on disk."""
    if kind not in RUN_LOG_KINDS:
        raise ValueError(f"unknown run_log kind: {kind!r}")
    with conn:
        conn.execute(
            "INSERT INTO run_log (tick, created_at, kind, detail) "
            "VALUES ((SELECT MAX(tick) FROM world_state), ?, ?, ?)",   # a subquery inside VALUES
            (datetime.now().strftime(TIME_FORMAT), kind, detail),
        )


# columns this code writes and reads that older run files don't have (give: to_agent, current_to;
# interviews: tick). A file without them was made under other rules and is never continued.
REQUIRED_COLUMNS = {"actions": ("to_agent",), "agent_state": ("current_to",), "interviews": ("tick",)}


@dataclass
class RunFile:
    """What inspect_run sees in a run file."""
    tick: int | None           # the newest saved tick; None = no tables or nothing saved yet
    missing: list[str]         # REQUIRED_COLUMNS the file lacks, e.g. ["actions.to_agent"]; [] = it fits
    cost: float                # what every model call so far cost, in USD
    start_time: str | None     # run_info.start_time (the village clock's start); None if there is none


def inspect_run(path: str) -> RunFile:
    """Look at a run file without changing it: opened read-only (mode=ro, like server.py), so no
    table, column or index is added, unlike connect(). The file must exist."""
    uri = Path(path).resolve().as_uri() + "?mode=ro"
    conn = sqlite3.connect(uri, uri=True)
    try:
        tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
        if "world_state" not in tables:
            return RunFile(tick=None, missing=[], cost=0.0, start_time=None)
        tick = conn.execute("SELECT MAX(tick) FROM world_state").fetchone()[0]
        missing = []
        for table, columns in REQUIRED_COLUMNS.items():
            # PRAGMA table_info: one row per column; row[1] is its name ([] if the table doesn't exist)
            have = {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}
            missing += [f"{table}.{column}" for column in columns if column not in have]
        cost = 0.0
        if "llm_calls" in tables:
            cost = conn.execute("SELECT COALESCE(SUM(cost_usd), 0) FROM llm_calls").fetchone()[0]
        start = conn.execute("SELECT start_time FROM run_info").fetchone() if "run_info" in tables else None
        return RunFile(tick=tick, missing=missing, cost=float(cost), start_time=start[0] if start else None)
    finally:
        conn.close()


def load_world(conn: sqlite3.Connection) -> World | None:
    """Rebuild the world from the last saved tick, or None if nothing is saved yet."""
    row = conn.execute("SELECT * FROM world_state ORDER BY tick DESC LIMIT 1").fetchone()
    if row is None:
        return None
    tick = row["tick"]
    run = conn.execute("SELECT * FROM run_info").fetchone()

    clock = SimClock()
    clock.start_time = datetime.fromisoformat(run["start_time"])   # reads old "T" rows too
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
            current = Action(a["current_action"], a["current_target"], a["current_amount"], a["current_to"])
        agents.append(Agent(
            name=a["agent"], age=ages[a["agent"]], place=a["place"],
            hunger=a["hunger"], energy=a["energy"], social=a["social"],
            asleep=bool(a["asleep"]),
            carrying=Storage(items=json.loads(a["carrying"]), capacity=settings.CARRY_MAX),
            current=current, progress=a["progress"], duration=a["duration"],
            dead=bool(a["dead"]), starving=a["starving"], talk_lines=a["talk_lines"],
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

# a record for the log 
@dataclass
class Request:
    purpose: str
    agent: str | None        # the agent's name, not the Agent object - SQL can only store simple variables not objects 
    tick: int | None
    system: list[str] # rules + personality
    prompt: list[str] # summary + situation

# it either has a stop_reason or an error message at one time
def log_call(conn: sqlite3.Connection, request: Request, reply: Reply | None, error: str | None) -> None:
    """Save one model call, successful or not, as one row in llm_calls.""" # docstring = explains what the function does
    # python keeps it alongside the function, comments get thrown away
    # the parts are joined back into one readable text; empty parts (no summary yet) are left out
    prompt = "\n\n".join(part for part in request.prompt if part)
    system = "\n\n".join(part for part in request.system if part)
    if reply is None:
        # the call failed: no answer, so the 9 answer columns are empty
        values = (
            request.tick, request.agent, request.purpose, prompt, system,
        ) + (None,) * 9 + (error,)
    else:
        values = (
            request.tick, request.agent, request.purpose, prompt, system,
            reply.text, reply.input_tokens, reply.cache_read_tokens, reply.cache_write_tokens,
            reply.output_tokens, reply.thinking_tokens, reply.call_cost, reply.seconds, reply.stop_reason,
            None,
        )
    with conn:
        conn.execute(
            """INSERT INTO llm_calls (
                   tick, agent, purpose, prompt, system_prompt,
                   response, input_tokens, cache_read_tokens, cache_write_tokens,
                   output_tokens, thinking_tokens, cost_usd, seconds, stop_reason,
                   error
               ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            values,
        )


if __name__ == "__main__":
    from sim.world import create_world

    conn = connect(":memory:")       # a temporary database that lives only in memory
    assert load_world(conn) is None  # nothing saved yet

    world = create_world()
    start_run(conn, world, name="test", brain="rules")
    version = conn.execute("SELECT code_version FROM run_info").fetchone()[0]
    print("code version:", version)
    assert version == "unknown" or version.removesuffix("+changes").isalnum()

    # the page's queries are answered from the index alone: a cost query and a token-sum query
    for query in [
        "SELECT COALESCE(SUM(cost_usd), 0) FROM llm_calls WHERE tick <= 5",
        "SELECT SUM(COALESCE(input_tokens, 0)), SUM(COALESCE(cache_write_tokens, 0)), "
        "SUM(COALESCE(cache_read_tokens, 0)), SUM(COALESCE(output_tokens, 0)) "
        "FROM llm_calls WHERE tick <= 5",
    ]:
        plan = [row[3] for row in conn.execute("EXPLAIN QUERY PLAN " + query)]
        assert any("COVERING INDEX llm_calls_for_view" in line for line in plan), (query, plan)

    # a file made with the old index gets the new one when it is opened again
    import tempfile
    with tempfile.TemporaryDirectory() as folder:
        old_file = str(Path(folder) / "old.db")
        old = connect(old_file)
        old.executescript("DROP INDEX llm_calls_for_view; "
                          "CREATE INDEX llm_calls_by_tick ON llm_calls (tick, cost_usd, error, purpose, agent);")
        old.close()
        reopened = connect(old_file)
        names = {r[0] for r in reopened.execute("SELECT name FROM sqlite_master WHERE type = 'index'")}
        reopened.close()
        assert "llm_calls_for_view" in names and "llm_calls_by_tick" not in names, names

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
    world.agents[2].dead = True
    world.agents[2].starving = 7200
    world.agents[0].current = Action("talk")
    world.agents[0].talk_lines = 3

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
    assert loaded.agents[2].dead and loaded.agents[2].starving == 7200   # the dead stay dead
    assert loaded.agents[0].talk_lines == 3      # a restart mid-conversation keeps the lines said

    assert conn.execute("SELECT COUNT(*) FROM world_state").fetchone()[0] == 2   # tick 0 and tick 2
    # saved_at: real local time in TIME_FORMAT, close to now, never going back
    first, second = [datetime.strptime(row[0], TIME_FORMAT) for row in
                     conn.execute("SELECT saved_at FROM world_state ORDER BY tick")]
    assert abs((datetime.now() - second).total_seconds()) < 5
    assert second >= first
    assert conn.execute("SELECT COUNT(*) FROM agent_state").fetchone()[0] == 10
    assert conn.execute("SELECT decided_by FROM actions").fetchone()[0] == "rules"
    assert conn.execute("SELECT kind, tick FROM events").fetchone()[:] == ("started", 1)
    stored = conn.execute("SELECT personality FROM agents WHERE name = 'Mia'").fetchone()[0]
    assert stored == PERSONALITIES["Mia"]          # the run records which texts it used

    # saving the same tick twice is a bug, and the database refuses it
    try:
        save_tick(conn, world, [], [])
    except sqlite3.IntegrityError as error:
        print("duplicate tick refused:", error)
    else:
        raise AssertionError("saving tick 2 twice should fail")
    assert conn.execute("SELECT COUNT(*) FROM agent_state").fetchone()[0] == 10   # nothing half-saved

    # --- messages: saved with the tick, read back by recent_heard ---
    conn = connect(":memory:")
    world = create_world()
    start_run(conn, world, name="test", brain="rules")
    window = settings.HEARD_WINDOW_SECONDS // settings.TICK_SECONDS   # 20 ticks
    said = [Message(t, "Ana", ["Ben"], f"line {t}") for t in range(30)]  # Ben hears ticks 0..29
    said += [Message(5, "Mia", ["Ana"], "old"),                          # Ana: one old line...
             Message(30, "Mia", ["Ana", "Vera"], "hi"),                  # ...two recent
             Message(31, "Ben", ["Ana"], "hello"),
             Message(31, "Leo", [], "nobody heard this")]
    world.clock.advance()
    save_tick(conn, world, [], [], said)
    assert conn.execute("SELECT COUNT(*) FROM messages").fetchone()[0] == 34

    # never more than the limit: the newest 10 of Ben's 20 lines in the window, oldest first
    heard = recent_heard(conn, "Ben", 29)
    print("Ben heard:", heard[0], "...", heard[-1])
    assert [t for _, t, _ in heard] == list(range(20, 30))
    assert heard[0] == ("Ana", 20, "line 20")

    # only inside the window: at tick 12, lines 0..12 are inside, the limit keeps 3..12
    assert [t for _, t, _ in recent_heard(conn, "Ben", 12)] == list(range(3, 13))

    # only for that listener, only inside the window, nothing from the future
    assert recent_heard(conn, "Ana", 31) == [("Mia", 30, "hi"), ("Ben", 31, "hello")]
    assert recent_heard(conn, "Ana", 29) == []                  # tick 5 is too old, 30 not yet said
    assert recent_heard(conn, "Ana", 5 + window - 1) == [("Mia", 5, "old")]
    assert recent_heard(conn, "Ana", 5 + window) == []          # exactly 10 min later: gone
    assert recent_heard(conn, "Vera", 31) == [("Mia", 30, "hi")]       # one line, two listeners
    assert recent_heard(conn, "Leo", 31) == []                        # nobody heard Leo, not even Leo
    row = conn.execute("SELECT listeners FROM messages WHERE speaker = 'Leo'").fetchone()
    assert json.loads(row["listeners"]) == []                         # still stored

    # save_tick without messages still works (the default)
    world.clock.advance()
    save_tick(conn, world, [], [])

    # --- notes: saved from decisions, read back by notebook ---
    def note(tick: int, agent: str, remember: str, important: bool = False) -> Decision:
        return Decision(tick=tick, agent=agent, action=Action("rest"), decided_by="ai",
                        remember=remember, important=important)

    world.clock.advance()
    save_tick(conn, world, [
        note(40, "Ana", "  wood is low  ", important=True),       # stripped
        note(40, "Ben", ""),                                      # empty: no row
        note(40, "Mia", "   "),                                   # only spaces: no row
        note(40, "Leo", "x" * 500),                               # cut to NOTE_MAX_CHARS
    ], [])
    assert notebook(conn, "Ana") == [(40, "wood is low", True)]
    assert notebook(conn, "Ben") == [] and notebook(conn, "Mia") == []
    assert notebook(conn, "Leo")[0][1] == "x" * settings.NOTE_MAX_CHARS

    # Vera writes 40 notes; every 2nd one (ticks 100, 102, ...) is important: 15 older ones, more than the limit
    for i in range(40):
        world.clock.advance()
        save_tick(conn, world, [note(100 + i, "Vera", f"note {i}", important=i % 2 == 0)], [])
    book = notebook(conn, "Vera")
    ticks = [t for t, _, _ in book]
    recent = list(range(140 - settings.NOTES_RECENT, 140))          # the newest NOTES_RECENT
    older = [t for t in range(100, 140 - settings.NOTES_RECENT) if t % 2 == 0]
    assert ticks == older[-settings.NOTES_IMPORTANT:] + recent      # oldest first
    assert ticks == sorted(ticks)
    assert all(important for t, _, important in book if t < recent[0])
    print("Vera's notebook:", ticks)

    # few notes: all of them, nothing repeated; and only the agent's own
    assert notebook(conn, "Ana") == [(40, "wood is low", True)]
    assert all(text.startswith("note") for _, text, _ in book)

    # an old important note stays when 20 newer ordinary ones push the rest out
    world.clock.advance()
    save_tick(conn, world, [note(200, "Mia", "plain old note"), note(200, "Mia", "keep this", important=True)], [])
    for i in range(20):
        world.clock.advance()
        save_tick(conn, world, [note(201 + i, "Mia", f"ordinary {i}")], [])
    book = notebook(conn, "Mia")
    assert book[0] == (200, "keep this", True)                     # first: it is the oldest shown
    assert "plain old note" not in [text for _, text, _ in book]   # pushed out
    assert [t for t, _, _ in book[1:]] == list(range(221 - settings.NOTES_RECENT, 221))
    assert len(book) == settings.NOTES_RECENT + 1
    print("notes tests passed")

        # --- log_call: one successful call and one failed call ---
    import math
    from sim.llm import Reply      # imported here, not at the top, so there's no circular import

    conn = connect(":memory:")

    request = Request(
        purpose="test", agent="Ana", tick=5,
        system=["RULES", "You are Ana, a careful mother."], prompt=["SUMMARY", "What do you do now?"],
    )
    reply = Reply(
        text="I check on the children.",
        input_tokens=36, output_tokens=237,
        cache_read_tokens=0, cache_write_tokens=0, thinking_tokens=81,
        call_cost=0.0001221, stop_reason="end_turn", seconds=2.3,
    )
    log_call(conn, request, reply, None)

    failed = Request(
        purpose="test", agent=None, tick=None,
        system=["RULES", "You are Ana, a careful mother."], prompt=["", "What do you do now?"],
    )
    log_call(conn, failed, None, "APIConnectionError: no internet")

    rows = conn.execute("SELECT * FROM llm_calls ORDER BY id").fetchall()
    print("llm_calls rows:", len(rows))
    assert len(rows) == 2

    ok, bad = rows
    # the successful call: everything filled in, no error
    assert ok["id"] == 1 and ok["tick"] == 5 and ok["agent"] == "Ana"
    assert ok["purpose"] == "test" and ok["system_prompt"] == "RULES\n\nYou are Ana, a careful mother."
    assert ok["prompt"] == "SUMMARY\n\nWhat do you do now?"          # the parts, joined
    assert ok["response"] == "I check on the children."
    assert ok["output_tokens"] == 237 and ok["thinking_tokens"] == 81
    assert math.isclose(ok["cost_usd"], 0.0001221)
    assert ok["stop_reason"] == "end_turn"
    assert ok["error"] is None

    # the failed call: the question is saved, the answer columns are empty
    assert bad["id"] == 2 and bad["agent"] is None and bad["tick"] is None
    assert bad["prompt"] == "What do you do now?"                    # the empty summary is left out
    assert bad["response"] is None and bad["cost_usd"] is None and bad["stop_reason"] is None
    assert bad["error"] == "APIConnectionError: no internet"

    print("log_call tests passed")

    # --- run_log: one row per add_run_log, tagged with the newest saved snapshot ---
    conn = connect(":memory:")
    add_run_log(conn, "interrupted", "before anything was saved")     # no snapshot yet: tick NULL
    world = create_world()
    start_run(conn, world, name="test", brain="ai")
    add_run_log(conn, "cost_warning", "over $10")                     # tick 0
    for _ in range(3):
        world.clock.advance()
        save_tick(conn, world, [], [])
    add_run_log(conn, "fallback_stop")                                # tick 3, detail defaults to ""
    rows = conn.execute("SELECT * FROM run_log ORDER BY id").fetchall()
    assert [(r["tick"], r["kind"], r["detail"]) for r in rows] == [
        (None, "interrupted", "before anything was saved"), (0, "cost_warning", "over $10"),
        (3, "fallback_stop", "")]
    created = datetime.strptime(rows[-1]["created_at"], TIME_FORMAT)  # real local time, now
    assert abs((datetime.now() - created).total_seconds()) < 5

    try:                                                              # a kind that isn't listed
        add_run_log(conn, "oops")
    except ValueError as error:
        print("unknown kind refused:", error)
    else:
        raise AssertionError("add_run_log accepted an unknown kind")
    assert conn.execute("SELECT COUNT(*) FROM run_log").fetchone()[0] == 3

    # its own transaction: committed at once, another connection sees it
    with tempfile.TemporaryDirectory() as folder:
        path = str(Path(folder) / "log.db")
        writer = connect(path)
        start_run(writer, create_world(), name="test", brain="ai")
        add_run_log(writer, "model_unavailable", "APIConnectionError")
        reader = sqlite3.connect(path)
        assert reader.execute("SELECT kind, tick FROM run_log").fetchall() == [("model_unavailable", 0)]
        reader.close()
        writer.close()
    print("run_log tests passed")

    # --- give: `to` is saved with the decision and with a give in progress, and loaded back ---
    conn = connect(":memory:")
    world = create_world()
    start_run(conn, world, name="test", brain="ai")
    ana = world.agents[0]
    ana.carrying.add("berries", 3)
    give = Action("give", "berries", 3, "Mia")
    ana.current, ana.progress, ana.duration = give, settings.TICK_SECONDS, settings.GIVE_SECONDS
    world.clock.advance()
    save_tick(conn, world, [Decision(0, "Ana", give, decided_by="ai"),
                            Decision(0, "Ben", Action("rest"), decided_by="ai")], [])
    assert [tuple(r) for r in conn.execute("SELECT agent, to_agent FROM actions ORDER BY id")] == [
        ("Ana", "Mia"), ("Ben", None)]                               # NULL for every other action
    loaded = load_world(conn)
    assert loaded.agents[0].current == give and loaded.agents[0].progress == settings.TICK_SECONDS
    assert loaded.agents == world.agents                              # a give in progress survives a restart
    assert loaded.agents[1].current is None
    print("give columns tests passed")

    # --- inspect_run: read-only, never changes the file ---
    with tempfile.TemporaryDirectory() as folder:
        folder = Path(folder)

        new = str(folder / "new.db")                                  # made by this code: fits
        writer = connect(new)
        world = create_world()
        start_run(writer, world, name="new", brain="ai")
        for _ in range(4):
            world.clock.advance()
            save_tick(writer, world, [], [])
        with writer:
            writer.executemany("INSERT INTO llm_calls (tick, purpose, prompt, system_prompt, cost_usd) "
                               "VALUES (?, 'decide', '', '', ?)", [(0, 0.25), (1, None), (2, 0.5)])
        writer.close()
        info = inspect_run(new)
        assert info == RunFile(tick=4, missing=[], cost=0.75,
                               start_time=world.clock.start_time.strftime(TIME_FORMAT)), info

        old = str(folder / "old.db")                                  # made before give: both columns missing
        writer = connect(old)
        start_run(writer, create_world(), name="old", brain="ai")
        writer.execute("ALTER TABLE actions DROP COLUMN to_agent")
        writer.execute("ALTER TABLE agent_state DROP COLUMN current_to")
        writer.close()
        before = Path(old).read_bytes()
        info = inspect_run(old)
        assert info.tick == 0 and info.missing == ["actions.to_agent", "agent_state.current_to"], info
        assert Path(old).read_bytes() == before                       # nothing added (connect() would)

        empty = folder / "empty.db"                                   # no tables at all
        empty.touch()
        assert inspect_run(str(empty)) == RunFile(tick=None, missing=[], cost=0.0, start_time=None)
        assert empty.read_bytes() == b""

        unsaved = str(folder / "unsaved.db")                          # tables, but no tick saved yet
        connect(unsaved).close()
        assert inspect_run(unsaved).tick is None
    print("inspect_run tests passed")

    print("all database tests passed")
