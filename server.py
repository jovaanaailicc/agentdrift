"""The web server for the page: python server.py [runs/run3.db]

Without a path it shows the newest runs/runN.db. It only reads: every request opens the file
read-only, and the simulation (python main.py) can keep writing to it at the same time (WAL).
Tests: python server.py --test
"""
import re
import sqlite3
import sys
from datetime import datetime
from pathlib import Path

from flask import Flask, request
from werkzeug.exceptions import HTTPException

from sim import settings, view

# Flask(__name__): the app looks for its "static" folder next to this file, wherever it's started from
app = Flask(__name__)
app.json.sort_keys = False        # keep the keys in view.py's order (Flask sorts them by default)

LIMIT_MAX = 1000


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
        writer.close()
        app.config["DB_PATH"] = str(path)
        client = app.test_client()                    # fake requests, no real server or port

        # /
        r = client.get("/")
        assert r.status_code == 200 and b"/api/state" in r.data
        r.close()                                     # send_static_file keeps index.html open until then

        # /api/state
        r = client.get("/api/state")
        assert r.status_code == 200, r.json
        assert r.json["tick"] == 2 and {"agents", "places", "storage", "cost_usd", "status"} <= r.json.keys()
        assert r.json["status"]["latest_tick"] == 2 and r.json["status"]["status"] == "running"
        assert list(r.json)[:3] == ["tick", "sim_time", "day"] and list(r.json)[-1] == "status"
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

        # /api/activity
        r = client.get("/api/activity")
        assert r.status_code == 200 and list(r.json) == ["tick", "agent", "entries"]
        assert r.json["agent"] is None
        assert [e["kind"] for e in r.json["entries"]] == ["decision", "decision", "speech"]
        r = client.get("/api/activity?agent=Ana&limit=1&tick=2")
        assert r.status_code == 200 and r.json["agent"] == "Ana" and len(r.json["entries"]) == 1
        assert client.get("/api/activity?agent=").json["agent"] is None          # empty = everyone
        assert client.get("/api/activity?limit=1000").status_code == 200
        for url, code in [("/api/activity?agent=Zed", 400), ("/api/activity?limit=0", 400),
                          ("/api/activity?limit=1001", 400), ("/api/activity?limit=ten", 400),
                          ("/api/activity?tick=abc", 400), ("/api/activity?tick=50", 404)]:
            r = client.get(url)
            assert r.status_code == code and list(r.json) == ["error"], (url, r.status_code, r.json)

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
        writer.close()
        assert sorted(p.name for p in folder.glob("run2.db*")) == ["run2.db"]
        app.config["DB_PATH"] = str(done)
        r = client.get("/api/state")
        assert r.status_code == 200 and r.json["status"]["status"] == "finished"
        assert client.get("/api/state?tick=0").json["status"]["status"] == "finished"

        # --- an empty file (made, nothing saved yet): 404 everywhere ---
        empty = folder / "run3.db"
        db.connect(str(empty)).close()
        app.config["DB_PATH"] = str(empty)
        for url in ["/api/state", "/api/logs", "/api/activity"]:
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

    print("all server tests passed")


if __name__ == "__main__":
    if sys.argv[1:] == ["--test"]:
        _tests()
    else:
        app.config["DB_PATH"] = str(choose_file(sys.argv[1:]))
        print("Reading", Path(app.config["DB_PATH"]).resolve())
        app.run(host="127.0.0.1", port=5000, debug=True)
