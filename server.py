"""The web server for the page: python server.py [runs/run3.db]

Without a path it shows the newest runs/runN.db. It only reads: every request opens the file
read-only, and the simulation (python main.py) can keep writing to it at the same time (WAL).
Tests: python server.py --test
"""
import re
import sqlite3
import sys
import threading
import time
from collections import deque
from datetime import datetime
from pathlib import Path

from flask import Flask, Response, g, got_request_exception, request
from werkzeug.exceptions import HTTPException

from sim import settings, view

# Flask(__name__): the app looks for its "static" folder next to this file, wherever it's started from
app = Flask(__name__)
app.json.sort_keys = False        # keep the keys in view.py's order (Flask sorts them by default)

LIMIT_MAX = 1000
SERVER_LOG_LINES = 1000     # /api/server-logs keeps this many of the newest lines


# --- the server's own log, for /api/server-logs ---
# A deque with maxlen is a fixed-size queue: when it is full, append() drops the oldest line.
# Flask answers requests on several threads at once, so the lock lets only one thread at a time
# add or copy lines (copying a deque while another thread appends to it raises an error).
_server_log: deque[str] = deque(maxlen=SERVER_LOG_LINES)
_server_log_lock = threading.Lock()


def server_log(text: str) -> None:
    """Add one line, starting with the real local time."""
    line = f"{datetime.now().strftime('%Y-%m-%d %H:%M:%S')} {text}"
    with _server_log_lock:
        _server_log.append(line)


@app.before_request
def _start_clock():
    """Runs before every request: remember when it started. `g` holds values for one request only."""
    g.started = time.perf_counter()


@app.after_request
def _log_request(response):
    """Runs after every request, errors included: one line with method, URL, status and duration."""
    started = getattr(g, "started", None)               # None if before_request never ran
    ms = (time.perf_counter() - started) * 1000 if started is not None else 0.0
    query = request.query_string.decode("utf-8", "replace")
    path = request.path + (f"?{query}" if query else "")
    server_log(f"{request.method} {path} {response.status_code} {ms:.1f} ms")
    return response                                     # after_request must give the response back


def _log_exception(sender, exception, **extra):
    """An unhandled error (a bug, or a broken file): one line with its type and message. A signal,
    not an error handler: it is sent for every unhandled error, also in debug mode, where Flask
    shows its debugger page instead of calling the handlers."""
    server_log(f"ERROR {request.method} {request.path}: {type(exception).__name__}: {exception}")


got_request_exception.connect(_log_exception, app)      # only for this app's errors


# --- opening the database ---

def newest_run(runs_dir: str | Path) -> Path | None:
    """runs/runN.db with the highest N (by number, so run10 comes after run9), or None.
    Like main.latest_run_number(), but importing main would load sim.llm and the API key."""
    numbered = []
    for path in Path(runs_dir).glob("run*.db"):
        rest = path.stem.removeprefix("run")     # "run12" -> "12"
        if rest.isdigit():                        # skip names like run_test.db
            numbered.append((int(rest), path))
    return max(numbered)[1] if numbered else None


def open_read_only(path: str | Path) -> sqlite3.Connection:
    """A read-only connection: every write raises sqlite3.OperationalError, and a missing
    file is an error instead of a new empty database. Never db.connect(): that one writes."""
    # as_uri() turns C:\Users\...\run3.db into file:///C:/Users/.../run3.db (spaces become %20)
    uri = Path(path).resolve().as_uri() + "?mode=ro"
    conn = sqlite3.connect(uri, uri=True)
    conn.row_factory = sqlite3.Row
    return conn


# --- errors: always JSON {"error": "..."} ---

class ApiError(Exception):
    """Raised anywhere inside a route; the handler below turns it into a JSON answer."""
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status
        self.message = message


@app.errorhandler(ApiError)
def api_error(error: ApiError):
    return {"error": error.message}, error.status       # (body, status code); a dict becomes JSON


@app.errorhandler(HTTPException)
def http_error(error: HTTPException):
    """Flask's own errors (an unknown URL, a wrong method) as JSON too, not an HTML page."""
    return {"error": error.description}, error.code


def _whole_number(name: str, default: int | None) -> int | None:
    """The query parameter ?name=... as an int; default if it isn't there; 400 if it isn't a whole number."""
    text = request.args.get(name)
    if text is None:
        return default
    if re.fullmatch(r"-?\d+", text) is None:
        raise ApiError(400, f"{name} must be a whole number, got {text!r}")
    return int(text)


def _tick(conn: sqlite3.Connection, asked: int | None) -> int:
    """The tick to show: the one asked for, or the newest. 404 if it isn't saved."""
    latest = view.latest_tick(conn)
    if latest is None:
        raise ApiError(404, "no tick saved yet")
    if asked is None:
        return latest
    if conn.execute("SELECT 1 FROM world_state WHERE tick = ?", (asked,)).fetchone() is None:
        raise ApiError(404, f"tick {asked} is not saved (the newest is {latest})")
    return asked


def _read(work):
    """Open the run file, call work(conn), always close it again: one connection per request."""
    conn = open_read_only(app.config["DB_PATH"])
    try:
        return work(conn)
    finally:
        conn.close()


# --- routes: @app.get("/url") makes Flask call the function for GET requests to that URL ---

@app.get("/")
def page():
    return app.send_static_file("index.html")


@app.get("/api/state")
def api_state():
    asked = _whole_number("tick", None)

    def work(conn):
        state = view.state_at(conn, _tick(conn, asked))
        state["status"] = view.run_status(conn, datetime.now())    # always about the newest tick
        run = conn.execute("SELECT name, brain FROM run_info").fetchone()
        state["run"] = {"file": Path(app.config["DB_PATH"]).name,  # which run the page is showing
                        "name": run["name"], "brain": run["brain"]}
        return state
    return _read(work)


@app.get("/api/logs")
def api_logs():
    asked = _whole_number("tick", None)

    def work(conn):
        tick = _tick(conn, asked)
        return {"tick": tick, "entries": view.logs(conn, tick)}
    return _read(work)


@app.get("/api/activity")
def api_activity():
    asked = _whole_number("tick", None)
    limit = _whole_number("limit", 200)
    if not 1 <= limit <= LIMIT_MAX:
        raise ApiError(400, f"limit must be between 1 and {LIMIT_MAX}, got {limit}")
    agent = request.args.get("agent") or None       # ?agent= (empty) means everyone

    def work(conn):
        tick = _tick(conn, asked)
        if agent is not None and conn.execute(
                "SELECT 1 FROM agents WHERE name = ?", (agent,)).fetchone() is None:
            raise ApiError(400, f"unknown agent {agent!r}")
        return {"tick": tick, "agent": agent, "entries": view.activity(conn, tick, agent, limit)}
    return _read(work)


@app.get("/api/cost")
def api_cost():
    asked = _whole_number("tick", None)

    def work(conn):
        return view.costs(conn, _tick(conn, asked))
    return _read(work)


@app.get("/api/memory")
def api_memory():
    """One agent's memory for the Notes tab: ?agent=Ana (required), ?tick=N, ?limit=500."""
    asked = _whole_number("tick", None)
    limit = _whole_number("limit", 500)
    if not 1 <= limit <= LIMIT_MAX:
        raise ApiError(400, f"limit must be between 1 and {LIMIT_MAX}, got {limit}")
    agent = request.args.get("agent")
    if not agent:                                    # missing, or ?agent= with nothing after it
        raise ApiError(400, "agent is required, e.g. /api/memory?agent=Ana")

    def work(conn):
        tick = _tick(conn, asked)
        if conn.execute("SELECT 1 FROM agents WHERE name = ?", (agent,)).fetchone() is None:
            raise ApiError(400, f"unknown agent {agent!r}")
        return view.memory(conn, tick, agent, limit)
    return _read(work)


@app.get("/api/server-logs")
def api_server_logs():
    """The server's own log as plain text, newest line last. Only for typing in the address bar:
    nothing on the page links here. ?n=100: only the last 100 lines."""
    n = _whole_number("n", SERVER_LOG_LINES)
    if not 1 <= n <= SERVER_LOG_LINES:
        raise ApiError(400, f"n must be between 1 and {SERVER_LOG_LINES}, got {n}")
    with _server_log_lock:
        lines = list(_server_log)[-n:]                  # a copy, taken while nobody appends
    return Response("".join(line + "\n" for line in lines), mimetype="text/plain")


# --- starting ---

def choose_file(args: list[str]) -> Path:
    """The run file from the command line, or the newest one. Exits with a message if there is none."""
    if args:
        path = Path(args[0])
    else:
        path = newest_run(settings.RUNS_DIR)
        if path is None:
            sys.exit(f"No runs/runN.db found in {Path(settings.RUNS_DIR).resolve()}. "
                     f"Start one with python main.py, or give a path: python server.py runs/run3.db")
    if not path.is_file():
        sys.exit(f"No such run file: {path.resolve()}")   # sys.exit with text: printed, exit code 1
    return path


def _tests() -> None:
    import json
    import subprocess
    import tempfile
    from sim import db
    from sim.action import Action, Decision
    from sim.actions import Message
    from sim.clock import SECONDS_PER_DAY
    from sim.world import create_world

    with tempfile.TemporaryDirectory() as folder:      # deleted at the end of the with block
        folder = Path(folder)

        # --- newest_run: by number, not by name ---
        for name in ["run2.db", "run10.db", "run9.db", "run_test.db", "notes.txt"]:
            (folder / name).touch()
        assert newest_run(folder) == folder / "run10.db"
        assert newest_run(folder / "missing") is None

        # --- a run file: 3 ticks, a decision, a line, a fallback; the writer closed again ---
        path = folder / "run 1.db"                     # a space, to check the URI
        writer = db.connect(str(path))
        world = create_world()
        db.start_run(writer, world, name="test", brain="ai")
        world.clock.advance()
        db.save_tick(writer, world, [
            Decision(0, "Ana", Action("eat", "berries"), decided_by="ai", reason="hungry"),
            Decision(0, "Ben", Action("rest"), decided_by="fallback", reason="fallback: bad"),
        ], [], [Message(0, "Ana", ["Ben"], "hi")])
        world.clock.advance()
        db.save_tick(writer, world, [], [])
        with writer:                                   # two model calls for /api/cost, both at tick 0
            writer.executemany(
                "INSERT INTO llm_calls (tick, agent, purpose, prompt, system_prompt, input_tokens, "
                "cache_write_tokens, cache_read_tokens, output_tokens, cost_usd) "
                "VALUES (?, ?, 'decide', '', '', 100, 0, 1000, 10, ?)",
                [(0, "Ana", 0.25), (0, "Ben", 0.5)])
        writer.close()
        app.config["DB_PATH"] = str(path)
        client = app.test_client()                    # fake requests, no real server or port

        # /
        r = client.get("/")
        assert r.status_code == 200 and b"/static/app.js" in r.data   # the real page, with its script
        r.close()                                     # send_static_file keeps index.html open until then

        # /api/state
        r = client.get("/api/state")
        assert r.status_code == 200, r.json
        assert r.json["tick"] == 2 and {"agents", "places", "storage", "cost_usd", "status"} <= r.json.keys()
        assert r.json["status"]["latest_tick"] == 2 and r.json["status"]["status"] == "running"
        assert list(r.json)[:3] == ["tick", "sim_time", "day"] and list(r.json)[-2:] == ["status", "run"]
        assert r.json["run"] == {"file": "run 1.db", "name": "test", "brain": "ai"}
        assert set(r.json["status"]) == {"status", "latest_tick", "saved_at", "seconds_since_save"}
        old = client.get("/api/state?tick=0").json
        assert old["tick"] == 0 and old["status"]["latest_tick"] == 2   # the status is about the newest tick
        for url, code in [("/api/state?tick=99", 404), ("/api/state?tick=-1", 404),
                          ("/api/state?tick=abc", 400), ("/api/state?tick=1.5", 400),
                          ("/api/state?tick=", 400)]:
            r = client.get(url)
            assert r.status_code == code and list(r.json) == ["error"], (url, r.status_code, r.json)

        # /api/logs
        r = client.get("/api/logs")
        assert r.status_code == 200 and list(r.json) == ["tick", "entries"] and r.json["tick"] == 2
        assert [e["kind"] for e in r.json["entries"]] == ["hour", "fallback"]
        old = client.get("/api/logs?tick=0").json            # the fallback was decided during step 0
        assert old["tick"] == 0 and old["entries"] == r.json["entries"]
        assert client.get("/api/logs?tick=7").status_code == 404
        assert client.get("/api/logs?tick=abc").status_code == 400

        # /api/logs: run_log rows (main.py's warnings and stops), all five kinds at tick 2, written in
        # a mixed order: the snapshot's notices come first, model_unavailable / interrupted after them
        writer = db.connect(str(path))
        for kind in ["model_unavailable", "interrupted", "cost_warning", "fallback_stop", "cost_stop"]:
            db.add_run_log(writer, kind, f"{kind} detail")
        writer.close()
        r = client.get("/api/logs")
        assert r.status_code == 200, r.json
        assert [(e["kind"], e["tick"]) for e in r.json["entries"]] == [
            ("hour", 0), ("fallback", 0), ("cost_warning", 2), ("fallback_stop", 2), ("cost_stop", 2),
            ("model_unavailable", 2), ("interrupted", 2)]
        stop = r.json["entries"][4]
        assert list(stop) == ["kind", "tick", "sim_time", "detail", "created_at"]
        assert stop["detail"] == "cost_stop detail" and stop["sim_time"] is not None
        assert [e["kind"] for e in client.get("/api/logs?tick=1").json["entries"]] == ["hour", "fallback"]

        # /api/activity
        r = client.get("/api/activity")
        assert r.status_code == 200 and list(r.json) == ["tick", "agent", "entries"]
        assert r.json["agent"] is None
        assert [e["kind"] for e in r.json["entries"]] == ["decision", "decision", "speech"]
        assert [e["to"] for e in r.json["entries"][:2]] == [None, None]    # `to` is sent (only give has one)
        r = client.get("/api/activity?agent=Ana&limit=1&tick=2")
        assert r.status_code == 200 and r.json["agent"] == "Ana" and len(r.json["entries"]) == 1
        assert client.get("/api/activity?agent=").json["agent"] is None          # empty = everyone
        assert client.get("/api/activity?limit=1000").status_code == 200
        for url, code in [("/api/activity?agent=Zed", 400), ("/api/activity?limit=0", 400),
                          ("/api/activity?limit=1001", 400), ("/api/activity?limit=ten", 400),
                          ("/api/activity?tick=abc", 400), ("/api/activity?tick=50", 404)]:
            r = client.get(url)
            assert r.status_code == code and list(r.json) == ["error"], (url, r.status_code, r.json)

        # /api/cost: the same tick rules as the other routes
        r = client.get("/api/cost")
        assert r.status_code == 200 and r.json["tick"] == 2, r.json
        assert {"last_step", "run", "session", "tokens", "cache", "by_purpose", "by_agent",
                "per_hour", "projection"} <= r.json.keys()
        assert r.json["run"] == 0.75 and r.json["last_step"] == 0.0           # tick 2: the step tagged 1
        assert r.json["by_agent"] == [{"agent": "Ben", "calls": 1, "cost": 0.5},
                                      {"agent": "Ana", "calls": 1, "cost": 0.25}]
        assert r.json["projection"]["warning_usd"] == settings.COST_WARNING_USD
        old = client.get("/api/cost?tick=0").json
        assert old["tick"] == 0 and old["run"] == 0.75 and old["last_step"] == 0.0   # no step done yet
        assert client.get("/api/cost?tick=1").json["last_step"] == 0.75     # step 0: both calls
        assert old["projection"]["estimate"] is None                        # no rate at tick 0
        for url, code in [("/api/cost?tick=99", 404), ("/api/cost?tick=abc", 400), ("/api/cost?tick=", 400)]:
            r = client.get(url)
            assert r.status_code == code and list(r.json) == ["error"], (url, r.status_code, r.json)

        # /api/memory: written straight into the file here, after the activity tests (notes and
        # summaries are activity entries too): Ana 3 notes, one important; Ben 1 note; a summary for Ana
        writer = db.connect(str(path))
        with writer:
            writer.executemany("INSERT INTO notes (tick, agent, text, important) VALUES (?, ?, ?, ?)",
                               [(0, "Ana", "berries at the north bush", 1), (1, "Ana", "Ben is tired", 0),
                                (2, "Ana", "after tick 2", 0), (1, "Ben", "Ben's own note", 0)])
            writer.execute("INSERT INTO memories (tick, agent, kind, text) VALUES (1, 'Ana', 'summary', 'Day one.')")
        writer.close()
        r = client.get("/api/memory?agent=Ana")
        assert r.status_code == 200, r.json
        assert list(r.json) == ["tick", "agent", "summary", "notebook", "notes", "total_notes"]
        assert r.json["tick"] == 2 and r.json["agent"] == "Ana" and r.json["total_notes"] == 3
        assert [n["text"] for n in r.json["notebook"]] == [
            "berries at the north bush", "Ben is tired", "after tick 2"]            # oldest first
        assert [n["text"] for n in r.json["notes"]] == [
            "after tick 2", "Ben is tired", "berries at the north bush"]            # newest first
        assert r.json["notes"][2]["important"] is True and r.json["notes"][0]["in_notebook"] is True
        assert r.json["summary"]["text"] == "Day one." and r.json["summary"]["tick"] == 1
        r = client.get("/api/memory?agent=Ana&tick=0&limit=1")
        assert r.status_code == 200 and r.json["tick"] == 0 and r.json["summary"] is None
        assert [n["text"] for n in r.json["notes"]] == ["berries at the north bush"] and r.json["total_notes"] == 1
        r = client.get("/api/memory?agent=Ana&limit=2")
        assert len(r.json["notes"]) == 2 and r.json["total_notes"] == 3 and len(r.json["notebook"]) == 3
        assert [n["text"] for n in client.get("/api/memory?agent=Ben").json["notes"]] == ["Ben's own note"]
        assert client.get("/api/memory?agent=Ana&limit=1000").status_code == 200
        for url, code in [("/api/memory", 400), ("/api/memory?agent=", 400), ("/api/memory?agent=Zed", 400),
                          ("/api/memory?agent=ana", 400),                      # names are case-sensitive
                          ("/api/memory?agent=Ana&limit=0", 400), ("/api/memory?agent=Ana&limit=1001", 400),
                          ("/api/memory?agent=Ana&limit=ten", 400), ("/api/memory?agent=Ana&tick=abc", 400),
                          ("/api/memory?agent=Ana&tick=99", 404), ("/api/memory?agent=Ana&tick=-1", 404)]:
            r = client.get(url)
            assert r.status_code == code and list(r.json) == ["error"], (url, r.status_code, r.json)
        json.dumps(client.get("/api/memory?agent=Ana").json)

        # unknown URL: JSON too
        r = client.get("/api/nothing")
        assert r.status_code == 404 and "error" in r.json

        # --- the server's connection can't write ---
        conn = open_read_only(path)
        try:
            conn.execute("INSERT INTO run_comments VALUES ('x', 'y')")
        except sqlite3.OperationalError as error:
            print("write refused:", error)
        else:
            raise AssertionError("a read-only connection wrote to the file")
        finally:
            conn.close()

        # --- reading while a writer is open (python main.py running next to the server) ---
        writer = db.connect(str(path))
        world.clock.advance()
        db.save_tick(writer, world, [], [])
        assert client.get("/api/state").json["tick"] == 3      # the new tick is seen at once
        writer.close()

        # --- a finished run, no writer open (no -wal / -shm files left) ---
        done = folder / "run2.db"
        done.unlink()                                          # the empty file from the newest_run test
        writer = db.connect(str(done))
        world = create_world()
        db.start_run(writer, world, name="done", brain="rules")
        world.clock.ticks = settings.SIM_DAYS * SECONDS_PER_DAY // settings.TICK_SECONDS
        db.save_tick(writer, world, [], [])
        writer.execute("DROP TABLE run_log")                   # like a file made before step 5.4
        writer.execute("ALTER TABLE actions DROP COLUMN to_agent")        # ...and before give
        writer.execute("ALTER TABLE agent_state DROP COLUMN current_to")
        writer.commit()
        writer.close()
        assert sorted(p.name for p in folder.glob("run2.db*")) == ["run2.db"]
        app.config["DB_PATH"] = str(done)
        r = client.get("/api/state")
        assert r.status_code == 200 and r.json["status"]["status"] == "finished"
        assert client.get("/api/state?tick=0").json["status"]["status"] == "finished"
        r = client.get("/api/logs")                            # no run_log table, opened read-only: still works
        assert r.status_code == 200 and {e["kind"] for e in r.json["entries"]} == {"hour"}, r.json
        r = client.get("/api/state")                           # no current_to / to_agent columns either
        assert r.status_code == 200 and all(a["action"] is None for a in r.json["agents"]), r.json
        assert client.get("/api/activity").status_code == 200

        # --- an empty file (made, nothing saved yet): 404 everywhere ---
        empty = folder / "run3.db"
        db.connect(str(empty)).close()
        app.config["DB_PATH"] = str(empty)
        for url in ["/api/state", "/api/logs", "/api/activity", "/api/cost", "/api/memory?agent=Ana"]:
            r = client.get(url)
            assert r.status_code == 404 and r.json == {"error": "no tick saved yet"}, (url, r.json)

        # --- a path that doesn't exist: a message, exit code 1, and no file made ---
        missing = folder / "run99.db"
        started = subprocess.run([sys.executable, __file__, str(missing)],
                                 capture_output=True, text=True, timeout=60)
        assert started.returncode == 1 and "No such run file" in started.stderr, started
        print("missing file:", started.stderr.strip())
        try:
            open_read_only(missing).close()
        except sqlite3.OperationalError:
            pass
        else:
            raise AssertionError("mode=ro opened a file that doesn't exist")
        assert not missing.exists()

        json.dumps(client.get("/api/activity").json)

        # --- an unhandled error (a file that isn't a database): 500 as JSON, and one ERROR line ---
        broken = folder / "notes.txt"
        broken.write_text("not a database")
        app.config["DB_PATH"] = str(broken)
        print("expected: Flask prints the traceback of a file that isn't a database:")
        r = client.get("/api/state")
        assert r.status_code == 500 and list(r.json) == ["error"], (r.status_code, r.data)

        # --- /api/server-logs: every request above, with its status code, newest last ---
        r = client.get("/api/server-logs")
        assert r.status_code == 200 and r.mimetype == "text/plain"
        lines = r.text.splitlines()
        assert 0 < len(lines) <= SERVER_LOG_LINES
        for expected in ["GET / 200", "GET /api/state 200 ", "GET /api/state?tick=99 404 ",
                         "GET /api/activity?agent=Zed 400 ", "GET /api/cost?tick=abc 400 ",
                         "GET /api/nothing 404 ", "GET /api/state 500 "]:
            assert any(expected in line for line in lines), expected
        assert any("ERROR GET /api/state: DatabaseError" in line for line in lines)
        assert lines[-1].endswith(" ms") and " GET /api/state 500 " in lines[-1]    # the newest is last
        assert re.fullmatch(r"\d{4}-\d\d-\d\d \d\d:\d\d:\d\d GET /api/state 500 \d+\.\d ms", lines[-1])
        print("server log, last line:", lines[-1])

        r = client.get("/api/server-logs?n=2")
        assert r.status_code == 200 and len(r.text.splitlines()) == 2
        assert r.text.splitlines()[-1].startswith(lines[-1][:19])           # ...the same newest lines
        assert "GET /api/server-logs 200" in r.text.splitlines()[-1]       # the request just before
        assert len(client.get("/api/server-logs?n=1000").text.splitlines()) <= SERVER_LOG_LINES
        for bad in ["0", "1001", "-5", "ten", "2.5", ""]:
            r = client.get(f"/api/server-logs?n={bad}")
            assert r.status_code == 400 and list(r.json) == ["error"], (bad, r.status_code)
        assert " 400 " in client.get("/api/server-logs?n=1").text          # the bad n's were logged too

        # the deque keeps only the newest SERVER_LOG_LINES lines
        for i in range(SERVER_LOG_LINES + 5):
            server_log(f"filler {i}")
        lines = client.get("/api/server-logs").text.splitlines()
        assert len(lines) == SERVER_LOG_LINES and lines[-1].endswith(f"filler {SERVER_LOG_LINES + 4}")

    print("all server tests passed")


if __name__ == "__main__":
    if sys.argv[1:] == ["--test"]:
        _tests()
    else:
        app.config["DB_PATH"] = str(choose_file(sys.argv[1:]))
        print("Reading", Path(app.config["DB_PATH"]).resolve())
        server_log(f"server started, reading {Path(app.config['DB_PATH']).resolve()}")
        app.run(host="127.0.0.1", port=5000, debug=True)
