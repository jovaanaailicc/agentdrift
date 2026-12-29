"""The web server for the page: python server.py [runs/run3.db]

Without a path it shows the newest runs/runN.db, looked up at every request, so a run started later
appears by itself. ?run=run3.db on any page or /api/ route shows another run from GET /api/runs.
It only reads: every request opens the file read-only, and the simulation (python main.py) can keep
writing to it at the same time (WAL).
/api/metrics (metrics/collect.py) is slow, so its newest result is kept in memory for a few files.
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

from judge import full as judge_full
from judge import results as judge_results
from judge.source import Source
from metrics.base import load_run, tick_time
from metrics.collect import collect
from sim import settings, view
from sim.clock import TIME_FORMAT
from sim.runfile import newest_run, open_read_only, run_files   # finding and opening run files

# Flask(__name__): the app looks for its "static" folder next to this file, wherever it's started from
app = Flask(__name__)
app.json.sort_keys = False        # keep the keys in view.py's order (Flask sorts them by default)
app.config["RUNS_DIR"] = settings.RUNS_DIR
app.config["DB_PATH"] = None      # the command-line file; None = the newest run in RUNS_DIR

LIMIT_MAX = 1000
REVIEW_HOURS_MAX = 24       # /api/review looks back at most this many village hours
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


# --- which run file a request reads ---

def _run_files() -> tuple[dict[str, Path], str | None]:
    """The files that may be opened, {name: path}, and the name shown without ?run: the command-line
    file, else the newest run (None if there is no run at all)."""
    fixed = app.config["DB_PATH"]
    files = run_files(app.config["RUNS_DIR"], fixed)
    if fixed is None:
        return files, next(iter(files), None)           # the first key: the newest
    fixed = Path(fixed).resolve()
    return files, next(name for name, path in files.items() if path.resolve() == fixed)


def _run_file() -> tuple[str, Path]:
    """This request's run file, (name, path). ?run= is only looked up among the allowed names, never
    made into a path, so ../ or a full path is just an unknown name: 404. Kept in `g`, so one request
    never sees two different runs."""
    if "run_file" not in g:
        files, default = _run_files()
        name = request.args.get("run", default)
        if name is None:
            raise ApiError(404, "no run file found")
        if name not in files or not files[name].is_file():      # not is_file: deleted meanwhile
            raise ApiError(404, f"no such run: {name!r}")
        g.run_file = name, files[name]
    return g.run_file


def _read(work):
    """Open the request's run file, call work(conn), always close it again: one connection per request."""
    conn = open_read_only(_run_file()[1])
    try:
        return work(conn)
    finally:
        conn.close()


# --- /api/metrics: measurements kept in memory ---
# collect() takes seconds on a 3-day run, so the newest result per run file is kept here (never in
# the file) and calculated again only when the run has new ticks and the result is old enough, or
# when the file now holds another run (deleted and made again under the same name): then always.
# The debug reloader starts a new process when the code changes: the kept results are lost then.
# The other routes never take these locks, so they keep answering while a calculation runs.
METRICS_SECONDS = 300            # a stored result younger than this is sent again even if the run has new ticks
METRICS_KEPT = 3                 # results of at most this many run files; the one unused for longest goes first

_metrics: dict[str, dict] = {}                  # resolved run path -> {"result", "run", "tick", "done"}, last used last
_metrics_locks: dict[str, threading.Lock] = {}  # resolved run path -> its own lock: one calculation at a time
_metrics_guard = threading.Lock()               # guards the two dicts (held only to read or replace an entry)


def _metrics_clock() -> float:
    """The clock for a result's age (the tests replace it)."""
    return time.monotonic()


def _metrics_lock(key: str) -> threading.Lock:
    """The lock of one run file, made on first use."""
    with _metrics_guard:
        return _metrics_locks.setdefault(key, threading.Lock())


def _stored_metrics(key: str) -> dict | None:
    """The file's entry, or None. Asking counts as using it: it moves to the end of the dict (a dict
    keeps the order its keys were added in)."""
    with _metrics_guard:
        entry = _metrics.pop(key, None)
        if entry is not None:
            _metrics[key] = entry
        return entry


def _store_metrics(key: str, entry: dict) -> None:
    """Replace the file's entry with a new one; an entry is never changed after it is stored.
    Then drop the entries unused for longest, until METRICS_KEPT are left."""
    with _metrics_guard:
        _metrics.pop(key, None)
        _metrics[key] = entry
        while len(_metrics) > METRICS_KEPT:
            del _metrics[next(iter(_metrics))]          # the first key


def _refresh() -> bool:
    """?refresh=1: don't send a stored result only because it is young. Missing or 0: False; else 400."""
    text = request.args.get("refresh")
    if text is None or text == "0":
        return False
    if text == "1":
        return True
    raise ApiError(400, f"refresh must be 0 or 1, got {text!r}")


def _run_id(conn: sqlite3.Connection) -> tuple[str, str]:
    """What tells one run from another made later in the same file: its name and created_at."""
    name, created_at = conn.execute("SELECT name, created_at FROM run_info").fetchone()
    return name, created_at


def _saved_steps(conn: sqlite3.Connection) -> tuple[int, tuple[str, str]]:
    """The run's newest tick and _run_id (cheap: no measurement). 404 if the file has no saved step yet."""
    run = load_run(conn)
    if run is None or run.latest_tick == 0:
        raise ApiError(404, "no saved steps yet")
    return run.latest_tick, _run_id(conn)


def _same_run(entry: dict | None, run_id: tuple[str, str], latest: int, asked_at: float) -> bool:
    """The stored result is of the run now in the file: the same name and created_at, checked before
    anything else. created_at has whole seconds only, so a file with fewer ticks than the result is
    another run too, unless the result finished after this request arrived (a request that waited for
    the lock read its tick before that result's calculation did)."""
    return (entry is not None and entry["run"] == run_id
            and (latest >= entry["tick"] or entry["done"] >= asked_at))


def _fresh_enough(entry: dict, latest: int, refresh: bool, now: float) -> bool:
    """A stored result of the same run can be sent: the run has no newer tick, or (without refresh)
    the result is young."""
    return latest <= entry["tick"] or (not refresh and now - entry["done"] < METRICS_SECONDS)


def _calculate_metrics(path: str) -> tuple[dict, tuple[str, str]]:
    """Every measurement of the run, with when and how fast it was calculated and the tick it describes,
    and the _run_id it belongs to. One read-only connection for all of it. The tests replace this function."""
    conn = open_read_only(path)
    try:
        run = load_run(conn)
        if run is None or run.latest_tick == 0:
            raise ApiError(404, "no saved steps yet")
        run_id = _run_id(conn)
        started = time.perf_counter()
        result = collect(conn, run)
        seconds = time.perf_counter() - started
    finally:
        conn.close()
    server_log(f"metrics {Path(path).name}: tick {run.latest_tick} in {seconds:.1f} s")
    return {
        "calculated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "seconds": round(seconds, 2),
        "tick": run.latest_tick,
        "sim_time": tick_time(run, run.latest_tick).strftime(TIME_FORMAT),
    } | result, run_id


# --- routes: @app.get("/url") makes Flask call the function for GET requests to that URL ---

@app.get("/")
def page():
    return app.send_static_file("index.html")


@app.get("/metrics")
def metrics_page():
    """The measurements page; static/metrics.js fills it from /api/metrics."""
    return app.send_static_file("metrics.html")


@app.get("/review")
def review_page():
    """The Agent review page; static/review.js fills it from /api/review."""
    return app.send_static_file("review.html")


@app.get("/analysis")
def analysis_page():
    """The analysis page: what the AI judge found; static/analysis.js fills it from /api/analysis."""
    return app.send_static_file("analysis.html")


@app.get("/api/runs")
def api_runs():
    """The runs the picker offers, newest first. A file that can't be read, or has nothing saved yet,
    stays in the list with an "error" and None for the rest, so one bad file never hides the others."""
    files, default = _run_files()
    now = datetime.now()
    runs = []
    for name, path in files.items():
        found, error = None, None
        try:
            conn = open_read_only(path)
            try:
                found = view.overview(conn, now)
            finally:
                conn.close()
            if found is None:
                error = "no tick saved yet"
        except Exception as problem:                    # not a database, a very old file, deleted, ...
            error = str(problem)
        if found is None:
            found = dict.fromkeys(["name", "brain", "first_time", "last_time", "day", "tick",
                                   "finished", "cost_usd"])      # every key with None
        runs.append({"file": name, **found, "error": error})
    return {"default": default, "automatic": app.config["DB_PATH"] is None, "runs": runs}


def _with_run(conn: sqlite3.Connection, result: dict) -> dict:
    """Add the run's status and which run the page is showing."""
    result["status"] = view.run_status(conn, datetime.now())       # always about the newest tick
    run = conn.execute("SELECT name, brain FROM run_info").fetchone()
    result["run"] = {"file": _run_file()[0], "name": run["name"], "brain": run["brain"]}
    return result


@app.get("/api/state")
def api_state():
    asked = _whole_number("tick", None)

    def work(conn):
        state = view.state_at(conn, _tick(conn, asked))
        return _with_run(conn, state)
    return _read(work)


@app.get("/api/review")
def api_review():
    """The Agent review page (view.review): ?hours=3 village hours back, ?tick=N."""
    asked = _whole_number("tick", None)
    hours = _whole_number("hours", 3)
    if not 1 <= hours <= REVIEW_HOURS_MAX:
        raise ApiError(400, f"hours must be between 1 and {REVIEW_HOURS_MAX}, got {hours}")

    def work(conn):
        return _with_run(conn, view.review(conn, _tick(conn, asked), hours))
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


@app.get("/api/errors")
def api_errors():
    """The Errors tab's counters (view.errors): the last village hour and the whole run, ?tick=N."""
    asked = _whole_number("tick", None)

    def work(conn):
        return view.errors(conn, _tick(conn, asked))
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


@app.get("/api/metrics")
def api_metrics():
    """Every measurement of the run (metrics/collect.py), kept in memory: see METRICS_SECONDS.
    ?refresh=1: calculate again if the run has new ticks, however young the stored result is.
    Another run in the same file (see _same_run) is always calculated, with or without refresh."""
    refresh = _refresh()                                   # 400 before anything is read
    path = str(_run_file()[1].resolve())                   # the key; 404 for an unknown run
    asked_at = _metrics_clock()                            # before anything else: see "finished while it waited"
    latest, run_id = _read(_saved_steps)                   # 404 without saved steps, 500 for a broken file
    entry = _stored_metrics(path)
    if _same_run(entry, run_id, latest, asked_at) and _fresh_enough(entry, latest, refresh, asked_at):
        return entry["result"]                             # no lock: nothing to wait for
    with _metrics_lock(path):                              # one calculation per file at a time
        entry = _stored_metrics(path)
        if _same_run(entry, run_id, latest, asked_at) and (
                entry["done"] >= asked_at or _fresh_enough(entry, latest, refresh, _metrics_clock())):
            return entry["result"]                         # finished while this request waited: fresh for it
        result, result_run = _calculate_metrics(path)      # if it raises, nothing is stored
        _store_metrics(path, {"result": result, "run": result_run, "tick": result["tick"],
                              "done": _metrics_clock()})
        return result


# The newest /api/analysis: (what it was made from, the result). Reading a 3-day run takes seconds, so it
# is only read again when the run or the judge's file changed. One calculation at a time.
_analysis: tuple[tuple, dict] | None = None
_analysis_lock = threading.Lock()


def _file_state(file: Path) -> list[tuple[int, int]]:
    """Changes whenever something was written: a WAL file's newest answers are in the -wal."""
    return [(p.stat().st_mtime_ns, p.stat().st_size) for p in (file, Path(f"{file}-wal")) if p.is_file()]


@app.get("/api/analysis")
def api_analysis():
    """The judge's saved answers about this run and what they mean: personality (judge/results.py), and
    under "full" the automatic checks and parts 2-5 (judge/full.py). It only reads runs/judge/<run>.db,
    and works without that file: then it says what would be graded. Asking the model is only done in the
    terminal (python -m judge), never from the page."""
    path = _run_file()[1].resolve()
    file = judge_results.results_file(path)
    state = _file_state(file)                               # before reading: a later write is then seen next time
    judge = open_read_only(file) if file.is_file() else None

    def work(conn):
        global _analysis
        run = load_run(conn)
        if run is None:
            raise ApiError(404, "no tick saved yet")
        made_from = (str(path), _run_id(conn), run.latest_tick, state)
        with _analysis_lock:
            if _analysis is None or _analysis[0] != made_from:
                result = judge_results.collect(conn, run, judge)
                result["full"] = judge_full.collect(Source(conn, run), judge, result)
                _analysis = (made_from, result)
            result = dict(_analysis[1])
        # the command the page shows: the path from where the server was started, if the file is under it
        shown = path.relative_to(Path.cwd()) if path.is_relative_to(Path.cwd()) else path
        result["command"] = f'python -m judge "{shown}"' if " " in str(shown) else f"python -m judge {shown}"
        return _with_run(conn, result)
    try:
        return _read(work)
    finally:
        if judge is not None:
            judge.close()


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
        app.config["RUNS_DIR"] = str(folder / "no_runs")     # never the real runs/
        app.config["DB_PATH"] = str(path)
        client = app.test_client()                    # fake requests, no real server or port

        # /
        r = client.get("/")
        assert r.status_code == 200 and b"/static/app.js" in r.data   # the real page, with its script
        assert b'href="/metrics"' in r.data           # the link to the measurements page
        r.close()                                     # send_static_file keeps index.html open until then

        # /metrics: the measurements page, its script, the link back; its own files exist
        r = client.get("/metrics")
        assert r.status_code == 200 and b"/static/metrics.js" in r.data and b'href="/"' in r.data
        assert b'rel="icon"' in r.data                # the tab icon: no /favicon.ico 404
        r.close()
        for name in ["metrics.css", "metrics.js"]:
            r = client.get(f"/static/{name}")
            assert r.status_code == 200, name
            r.close()

        # /review: the Agent review page, its script, its links; both other pages link to it
        r = client.get("/review")
        assert r.status_code == 200 and b"/static/review.js" in r.data
        assert b'href="/"' in r.data and b'href="/metrics"' in r.data
        r.close()
        for name in ["review.css", "review.js"]:
            r = client.get(f"/static/{name}")
            assert r.status_code == 200, name
            r.close()
        for url in ["/", "/metrics"]:
            r = client.get(url)
            assert b'href="/review"' in r.data, url
            r.close()

        # the tabs: the same four links on every page, in the same order, and only the open page marked
        pages = [b"/", b"/metrics", b"/review", b"/analysis"]
        for page_url in pages:
            r = client.get(page_url.decode())
            tabs = r.data.split(b'<nav id="page-tabs"')[1].split(b"</nav>")[0]
            assert re.findall(rb'href="([^"]*)"', tabs) == pages, page_url
            assert re.findall(rb'href="([^"]*)" aria-current="page"', tabs) == [page_url]
            assert tabs.count(b"aria-current") == 1, page_url
            r.close()

        # /analysis: the page, its script, its links; every other page links to it
        r = client.get("/analysis")
        assert r.status_code == 200 and b"/static/analysis.js" in r.data
        assert all(link in r.data for link in [b'href="/"', b'href="/metrics"', b'href="/review"'])
        r.close()
        for name in ["analysis.css", "analysis.js"]:
            r = client.get(f"/static/{name}")
            assert r.status_code == 200, name
            r.close()
        for url in ["/", "/metrics", "/review"]:
            r = client.get(url)
            assert b'href="/analysis"' in r.data, url
            r.close()

        # /api/analysis: without the judge's file nothing is graded, and none is made
        r = client.get("/api/analysis")
        assert r.status_code == 200 and r.json["tick"] == 2 and r.json["wanted"] == 0, r.json
        assert [a["name"] for a in r.json["agents"]] == [name for name, _ in settings.FAMILY]
        assert r.json["run"]["file"] == "run 1.db" and r.json["cost_usd"] == 0
        assert not (folder / "judge").exists()
        parts = r.json["full"]
        assert [c["state"] for c in parts["checks"]] == ["not done", "not done"] and parts["check_these"] == []
        assert [p["part"] for p in parts["parts"]] == ["promises", "interviews", "summaries", "inventions"]
        assert {p["answer"] for p in parts["parts"]} == {"Not graded."}
        # kept in memory until something is written; the kept result isn't changed by a request
        first = _analysis
        assert client.get("/api/analysis").json["full"] == parts and _analysis is first
        file = judge_results.results_file(folder / "run 1.db")
        judge = judge_full.jobs.open_jobs(judge_full.ask.open_results(file))
        with judge:                                                 # an answer to nothing this run asks: only its price shows
            judge.execute("INSERT INTO job_batches (id, round, done) VALUES ('b', 1, 1)")
            judge.execute("INSERT INTO jobs (id, round, part, key, batch, stop_reason, answer, cost_usd) "
                          "VALUES ('x', 1, 'promises', 'k', 'b', 'end_turn', '{}', 0.5)")
        assert client.get("/api/analysis").json["full"]["total_usd"] == 0.5 and _analysis is not first
        judge.close()
        for left in file.parent.iterdir():
            left.unlink()
        file.parent.rmdir()
        assert client.get("/api/analysis").json["full"] == parts

        # /api/review
        r = client.get("/api/review")
        assert r.status_code == 200 and r.json["tick"] == 2 and r.json["hours"] == 3, r.json
        assert [a["name"] for a in r.json["agents"]] == [name for name, _ in settings.FAMILY]
        assert r.json["status"]["status"] == "running" and r.json["run"]["file"] == "run 1.db"
        assert client.get("/api/review?hours=12&tick=1").json["tick"] == 1
        for bad in ["0", "25", "-1", "abc", ""]:
            r = client.get(f"/api/review?hours={bad}")
            assert r.status_code == 400 and list(r.json) == ["error"], (bad, r.json)
        assert client.get("/api/review?tick=99").status_code == 404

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

        # /api/errors: the same tick rules as /api/cost. Step 0: Ana decided (ai), Ben's was a fallback
        r = client.get("/api/errors")
        assert r.status_code == 200 and list(r.json) == ["tick", "hour", "run"] and r.json["tick"] == 2, r.json
        assert r.json["hour"]["first_tick"] == 0 and r.json["hour"]["steps"] == 2    # less than an hour
        rows = {row["agent"]: row for row in r.json["run"]["rows"]}
        assert list(rows) == ["Ana", "Ben", "Vera", "Leo", "Mia", "family"]
        assert rows["Ben"]["fallbacks"] == {"count": 1, "of": 1, "share": 1.0, "share_text": "100.0%"}
        assert rows["Ana"]["fallbacks"]["share_text"] == "0.0%"
        assert rows["Vera"]["fallbacks"]["share_text"] == "-" and rows["Vera"]["cancelled"] == {"count": 0}
        assert rows["family"]["fallbacks"]["count"] == 1 and rows["family"]["family"] is True
        assert all(row["dead"] is False for row in r.json["hour"]["rows"])
        old = client.get("/api/errors?tick=0").json                    # no step done yet
        assert old["tick"] == 0 and old["run"]["steps"] == 0
        assert all(row["fallbacks"]["count"] == 0 for row in old["run"]["rows"])
        for url, code in [("/api/errors?tick=99", 404), ("/api/errors?tick=-1", 404),
                          ("/api/errors?tick=abc", 400), ("/api/errors?tick=", 400)]:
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

        _metrics_tests(folder)
        _run_tests(folder)

    # --- importing the server (and metrics/) doesn't load the API client ---
    check = ("import server, sys; bad = {'anthropic', 'sim.llm'} & set(sys.modules); "
             "sys.exit(f'loaded {bad}' if bad else 0)")
    started = subprocess.run([sys.executable, "-c", check], cwd=Path(__file__).resolve().parent,
                             capture_output=True, text=True, timeout=60)
    assert started.returncode == 0, started

    print("all server tests passed")


def _metrics_tests(folder: Path) -> None:
    """/api/metrics, with a fake clock (never a real timer) and the calculation counted or replaced."""
    from sim import db
    from metrics.sample import add_steps, make_run

    real_calculate, real_clock = _calculate_metrics, _metrics_clock
    now = [0.0]                                        # the fake clock: the tests move it by hand
    calls: list[str] = []                              # one entry per calculation, its path

    def counted(path: str) -> dict:
        calls.append(path)
        return real_calculate(path)

    def use(calculate) -> None:
        """Swap the module's own functions: the route looks them up by name when it runs."""
        globals()["_calculate_metrics"] = calculate
        with _metrics_guard:
            _metrics.clear()
            _metrics_locks.clear()

    def run_file(name: str, steps: int):
        path = folder / name
        writer = db.connect(str(path))
        world = make_run(writer, name=name.removesuffix(".db"), steps=steps)
        writer.close()
        return path, world

    def more_steps(path: Path, world, steps: int) -> None:
        writer = db.connect(str(path))
        add_steps(writer, world, steps)
        writer.close()

    def replace_run(path: Path, steps: int, created_at: str) -> None:
        """Delete the file (with its -wal and -shm) and make a new run there; created_at set by hand,
        because two runs made in the same second would get the same one."""
        for old in [path, Path(f"{path}-wal"), Path(f"{path}-shm")]:
            old.unlink(missing_ok=True)
        writer = db.connect(str(path))
        make_run(writer, name=path.stem, steps=steps)
        with writer:
            writer.execute("UPDATE run_info SET created_at = ?", (created_at,))
        writer.close()

    def get(client, path: Path, query: str = ""):
        app.config["DB_PATH"] = str(path)
        return client.get("/api/metrics" + query)

    FIRST = ["calculated_at", "seconds", "tick", "sim_time"]
    a, world_a = run_file("metrics_a.db", 120)
    b, _ = run_file("metrics_b.db", 60)
    snapshot0, _ = run_file("metrics_z.db", 0)
    before = {b: b.read_bytes(), snapshot0: snapshot0.read_bytes()}      # never written again
    client = app.test_client()
    globals()["_metrics_clock"] = lambda: now[0]
    try:
        # --- first call calculates; the second is the stored one ---
        use(counted)
        r = get(client, a)
        assert r.status_code == 200, r.json
        assert list(r.json)[:4] == FIRST and r.json["tick"] == 120 and len(calls) == 1
        assert list(r.json)[4:] == ["run", "days", "agents", "measurements", "errors", "limits", "legend"]
        assert isinstance(r.json["seconds"], float) and r.json["seconds"] == round(r.json["seconds"], 2)
        first = r.json
        assert get(client, a).json == first and len(calls) == 1

        # --- new ticks, but young: stored; old: calculated again ---
        more_steps(a, world_a, 10)
        now[0] += 100
        assert get(client, a).json["calculated_at"] == first["calculated_at"] and len(calls) == 1
        now[0] += METRICS_SECONDS
        r = get(client, a)
        assert r.json["tick"] == 130 and len(calls) == 2

        # --- refresh=1: new ticks -> calculated, however young; no new ticks -> stored ---
        more_steps(a, world_a, 10)
        now[0] += 1
        r = get(client, a, "?refresh=1")
        assert r.status_code == 200 and r.json["tick"] == 140 and len(calls) == 3
        assert get(client, a, "?refresh=1").json == r.json and len(calls) == 3
        more_steps(a, world_a, 10)
        assert get(client, a, "?refresh=0").json["tick"] == 140 and len(calls) == 3   # young: stored
        for bad in ["", "2", "true", "yes"]:
            r = get(client, a, f"?refresh={bad}")
            assert r.status_code == 400 and list(r.json) == ["error"], (bad, r.status_code, r.json)
        assert len(calls) == 3

        # --- two run files: each its own result ---
        r = get(client, b)
        assert r.status_code == 200 and r.json["tick"] == 60 and len(calls) == 4
        assert get(client, a).json["tick"] == 140 and len(calls) == 4         # A's stored result
        assert get(client, b).json == r.json and len(calls) == 4
        assert len(_metrics) == 2

        # --- a file replaced by another run while the stored result is young: always calculated ---
        use(counted)
        replaced = folder / "metrics_r.db"
        key = str(replaced.resolve())
        OLD = "2026-12-17 09:00:00"
        for i, (steps, query) in enumerate([(60, ""), (60, "?refresh=1"), (240, ""), (240, "?refresh=1"),
                                            (120, ""), (120, "?refresh=1")]):
            replace_run(replaced, 120, OLD)
            now[0] += 1
            assert get(client, replaced).json["tick"] == 120
            stored = len(calls)
            new = f"2026-12-17 10:00:{i:02d}"
            replace_run(replaced, steps, new)               # shorter, longer, the same number of ticks
            now[0] += 1                                     # young, and finished before this request
            r = get(client, replaced, query)
            assert r.status_code == 200 and r.json["tick"] == steps and len(calls) == stored + 1, (steps, query)
            assert _metrics[key]["run"] == ("metrics_r", new) and r.json["run"]["name"] == "metrics_r"
            assert get(client, replaced, query).json == r.json and len(calls) == stored + 1   # then stored again

        # the same name and created_at (made in the same second) but fewer ticks: another run too
        replace_run(replaced, 120, OLD)
        now[0] += 1
        assert get(client, replaced).json["tick"] == 120
        stored = len(calls)
        replace_run(replaced, 60, OLD)
        now[0] += 1
        r = get(client, replaced)
        assert r.json["tick"] == 60 and len(calls) == stored + 1 and _metrics[key]["run"] == ("metrics_r", OLD)

        # --- the real collect(): the same as calling it directly; sim_time as saved ---
        conn = open_read_only(a)
        try:
            run = load_run(conn)
            direct = collect(conn, run)
            saved_time = conn.execute("SELECT sim_time FROM world_state WHERE tick = ?",
                                      (run.latest_tick,)).fetchone()[0]
        finally:
            conn.close()
        use(counted)
        r = get(client, a)
        assert r.json["tick"] == run.latest_tick == 150 and r.json["sim_time"] == saved_time
        assert {key: value for key, value in r.json.items() if key not in FIRST} == direct

        # --- errors: nothing calculated, nothing stored ---
        use(counted)
        calls.clear()
        empty = folder / "metrics_empty.db"
        db.connect(str(empty)).close()                       # tables, no rows
        zero = folder / "metrics_zero.db"
        zero.touch()                                         # no tables at all
        for path in [snapshot0, empty, zero]:
            r = get(client, path)
            assert r.status_code == 404 and list(r.json) == ["error"], (path, r.status_code, r.json)
        not_db = folder / "metrics.txt"
        not_db.write_text("not a database " * 100)
        print("expected: Flask prints the traceback of a file that isn't a database:")
        r = get(client, not_db)
        assert r.status_code == 500 and list(r.json) == ["error"], (r.status_code, r.data)
        assert calls == [] and _metrics == {}

        # --- a failed calculation isn't stored: the next request tries again ---
        def fails_once(path: str) -> dict:
            calls.append(path)
            if len(calls) == 1:
                raise RuntimeError("a broken calculation")
            return real_calculate(path)

        use(fails_once)
        print("expected: Flask prints the traceback of a broken calculation:")
        r = get(client, a)
        assert r.status_code == 500 and list(r.json) == ["error"] and _metrics == {}
        r = get(client, a)
        assert r.status_code == 200 and len(calls) == 2

        # --- two requests at once for one file: one calculation, both get it ---
        # The fake calculation for A blocks until the test sets `release`, so the test decides the order.
        # SignallingLock stands in for A's lock only to tell the test that the second request has
        # reached the lock and is waiting there: without it the test would have to sleep and hope.
        started, release, second_arrived = threading.Event(), threading.Event(), threading.Event()

        def blocking(path: str) -> dict:
            calls.append(path)
            result = real_calculate(path)                     # A's tick is read before the new one comes
            if path == str(a.resolve()):
                started.set()
                assert release.wait(10), "the test never released the calculation"
            return result

        class SignallingLock:
            def __init__(self):
                self.lock = threading.Lock()
                self.entered = 0

            def __enter__(self):
                with _metrics_guard:
                    self.entered += 1
                    if self.entered == 2:
                        second_arrived.set()
                self.lock.acquire()
                return self

            def __exit__(self, *exc):
                self.lock.release()

        use(blocking)
        calls.clear()
        with _metrics_guard:
            _metrics_locks[str(a.resolve())] = SignallingLock()
        answers: dict[str, object] = {}

        def ask(name: str, query: str) -> None:
            answers[name] = app.test_client().get("/api/metrics" + query)     # each thread its own client

        now[0] = 0.0
        app.config["DB_PATH"] = str(a)
        first_thread = threading.Thread(target=ask, args=("first", ""))
        first_thread.start()
        assert started.wait(10), "the first request never started calculating"
        state = client.get("/api/state")                      # other routes don't wait
        assert state.status_code == 200, state.json
        assert get(client, b).status_code == 200              # another file doesn't wait either
        more_steps(a, world_a, 1)                             # a new tick while A is being calculated
        now[0] = 10.0
        app.config["DB_PATH"] = str(a)
        second_thread = threading.Thread(target=ask, args=("second", "?refresh=1"))
        second_thread.start()
        assert second_arrived.wait(10), "the second request never reached the lock"
        now[0] = 20.0
        release.set()
        first_thread.join(30)
        second_thread.join(30)
        assert not first_thread.is_alive() and not second_thread.is_alive()
        one, two = answers["first"], answers["second"]
        assert one.status_code == 200 and two.status_code == 200, (one.json, two.json)
        assert one.json["calculated_at"] == two.json["calculated_at"] and one.json["tick"] == two.json["tick"]
        assert one.json["tick"] == 150                        # the new tick came while it waited
        assert calls.count(str(a.resolve())) == 1 and calls.count(str(b.resolve())) == 1, calls
        now[0] = 30.0
        later = get(client, a, "?refresh=1")                  # asked after it finished: new tick -> again
        assert later.json["tick"] == 151 and calls.count(str(a.resolve())) == 2

        # --- the run files were only read (A since its last write, the others since they were made) ---
        before[a] = a.read_bytes()
        use(counted)
        for path in [a, b, snapshot0]:
            get(client, path, "?refresh=1")
        assert all(path.read_bytes() == data for path, data in before.items())
    finally:
        globals()["_calculate_metrics"], globals()["_metrics_clock"] = real_calculate, real_clock
        with _metrics_guard:
            _metrics.clear()
            _metrics_locks.clear()
    print("all metrics route tests passed")


def _run_tests(folder: Path) -> None:
    """Choosing a run: /api/runs, ?run= on every route, and how many results /api/metrics keeps."""
    from urllib.parse import quote
    from sim import db
    from sim.clock import SECONDS_PER_DAY
    from sim.world import create_world
    from metrics.sample import make_run

    runs = folder / "runs"
    backup = folder / "backup"
    runs.mkdir()
    backup.mkdir()
    app.config["RUNS_DIR"] = str(runs)
    app.config["DB_PATH"] = None                             # as without a command-line file
    client = app.test_client()
    ROUTES = ["/api/state", "/api/logs", "/api/activity", "/api/cost", "/api/errors",
              "/api/memory?agent=Ana", "/api/metrics", "/api/review", "/api/analysis"]

    def run_file(path: Path, steps: int, brain: str = "ai") -> Path:
        writer = db.connect(str(path))
        make_run(writer, start="2026-12-16 08:00:00", name=path.stem, steps=steps, brain=brain)
        writer.close()
        return path

    def get(url: str, run: str | None = None):
        if run is not None:
            url += ("&" if "?" in url else "?") + "run=" + quote(run, safe="")
        return client.get(url)

    def listed() -> list[str]:
        return [run["file"] for run in get("/api/runs").json["runs"]]

    # --- no run at all ---
    r = get("/api/runs")
    assert r.status_code == 200 and r.json == {"default": None, "automatic": True, "runs": []}, r.json
    for url in ROUTES:
        r = get(url)
        assert r.status_code == 404 and r.json == {"error": "no run file found"}, (url, r.json)

    # --- one run, unfinished ---
    run9 = run_file(runs / "run9.db", 5)
    writer = db.connect(str(run9))
    with writer:
        writer.execute("INSERT INTO llm_calls (tick, agent, purpose, prompt, system_prompt, input_tokens, "
                       "cache_write_tokens, cache_read_tokens, output_tokens, cost_usd) "
                       "VALUES (0, 'Ana', 'decide', '', '', 100, 0, 1000, 10, 0.25)")
    writer.close()
    r = get("/api/runs")
    assert r.json == {"default": "run9.db", "automatic": True, "runs": [{
        "file": "run9.db", "name": "run9", "brain": "ai", "first_time": "2026-12-16 08:00:00",
        "last_time": "2026-12-16 08:02:30", "day": 1, "tick": 5, "finished": False, "cost_usd": 0.25,
        "error": None}]}, r.json

    # --- several: by number (run10 before run9), a finished one, other files left out ---
    run_file(runs / "run10.db", 7, brain="rules")
    writer = db.connect(str(runs / "run2.db"))
    world = create_world()
    db.start_run(writer, world, name="run2", brain="rules")
    world.clock.ticks = settings.SIM_DAYS * SECONDS_PER_DAY // settings.TICK_SECONDS
    db.save_tick(writer, world, [], [])
    writer.close()
    run_file(runs / "run_test.db", 2)
    (runs / "notes.txt").write_text("not a run")
    r = get("/api/runs")
    assert [(run["file"], run["brain"], run["finished"]) for run in r.json["runs"]] == [
        ("run10.db", "rules", False), ("run9.db", "ai", False), ("run2.db", "rules", True)], r.json
    assert r.json["default"] == "run10.db" and r.json["runs"][2]["tick"] == world.clock.ticks

    # --- every route: ?run= gives that file's data; without it, the newest run's ---
    for url in ROUTES:
        for run, tick in [("run9.db", 5), ("run10.db", 7), (None, 7)]:
            r = get(url, run)
            assert r.status_code == 200 and r.json["tick"] == tick, (url, run, r.json)
    assert get("/api/state", "run9.db").json["run"] == {"file": "run9.db", "name": "run9", "brain": "ai"}
    assert get("/api/state", "run10.db").json["run"]["file"] == "run10.db"
    assert get("/api/state").json["run"]["file"] == "run10.db"
    assert get("/api/cost", "run9.db").json["run"] == 0.25 and get("/api/cost", "run10.db").json["run"] == 0.0
    assert get("/api/state?tick=6", "run10.db").json["tick"] == 6          # together with ?tick
    assert get("/api/state?tick=6", "run9.db").status_code == 404          # run9 has only 5

    # --- names that aren't in the list: 404, also when such a file exists; the pages still load ---
    outside = run_file(backup / "run9.db", 3)
    for bad in ["", "run99.db", "run9", "run_test.db", "notes.txt", "run9.db/", "./run9.db",
                "../backup/run9.db", "..\\backup\\run9.db", "../runs/run9.db", str(outside),
                str(run9), run9.as_posix(), run9.as_uri(), "run9.db\0"]:
        for url in ROUTES:
            r = get(url, bad)
            assert r.status_code == 404 and list(r.json) == ["error"], (url, bad, r.status_code, r.json)
        for page_url in ["/", "/metrics", "/review", "/analysis"]:
            r = get(page_url, bad)
            assert r.status_code == 200, (page_url, bad)
            r.close()                                       # as in _tests: closes the html file
    for script in ["/", "/metrics", "/review", "/analysis"]:             # every page loads the picker
        r = get(script)
        assert b"/static/runs.js" in r.data and b'id="run-list"' in r.data, script
        r.close()
    r = get("/static/runs.js")
    assert r.status_code == 200
    r.close()

    # --- a run made while the server runs: listed, and shown without ?run ---
    run_file(runs / "run11.db", 4)
    assert listed() == ["run11.db", "run10.db", "run9.db", "run2.db"]
    assert get("/api/state").json["run"]["file"] == "run11.db" and get("/api/state").json["tick"] == 4
    assert get("/api/state", "run9.db").json["tick"] == 5                  # a chosen run stays

    # --- a command-line file: the default whatever is newer; listed once ---
    app.config["DB_PATH"] = str(run9)
    r = get("/api/runs")
    assert r.json["default"] == "run9.db" and r.json["automatic"] is False
    assert listed() == ["run11.db", "run10.db", "run9.db", "run2.db"]
    assert get("/api/state").json["tick"] == 5 and get("/api/state", "run11.db").json["tick"] == 4

    # one from another folder with the same name: both can be chosen
    app.config["DB_PATH"] = str(outside)
    assert listed() == ["backup/run9.db", "run11.db", "run10.db", "run9.db", "run2.db"]
    assert get("/api/state").json["tick"] == 3 and get("/api/state").json["run"]["file"] == "backup/run9.db"
    assert get("/api/state", "backup/run9.db").json["tick"] == 3
    assert get("/api/state", "run9.db").json["tick"] == 5

    # deleted while the server runs
    app.config["DB_PATH"] = str(folder / "gone.db")
    r = get("/api/state")
    assert r.status_code == 404 and list(r.json) == ["error"] and not (folder / "gone.db").exists()
    app.config["DB_PATH"] = None

    # --- /api/metrics keeps at most METRICS_KEPT results; the one unused for longest goes first ---
    real_calculate = _calculate_metrics
    calls: list[str] = []

    def counted(path: str):
        calls.append(Path(path).name)
        return real_calculate(path)

    def kept() -> list[str]:
        return [Path(key).name for key in _metrics]

    run_file(runs / "run8.db", 6)
    with _metrics_guard:
        _metrics.clear()
    globals()["_calculate_metrics"] = counted
    try:
        for name in ["run8.db", "run9.db", "run10.db"]:
            assert get("/api/metrics", name).status_code == 200
        assert get("/api/metrics", "run8.db").json["tick"] == 6            # used again: not the oldest now
        assert calls == ["run8.db", "run9.db", "run10.db"] and kept() == ["run9.db", "run10.db", "run8.db"]
        assert get("/api/metrics", "run11.db").json["tick"] == 4
        assert METRICS_KEPT == 3 and kept() == ["run10.db", "run8.db", "run11.db"]    # run9 dropped
        get("/api/metrics", "run8.db")
        assert len(calls) == 4                                             # still kept
        assert get("/api/metrics", "run9.db").json["tick"] == 5 and len(calls) == 5   # calculated again
        for name in ["run10.db", "run11.db", "run8.db", "run9.db"] * 2:
            get("/api/metrics", name)
            assert len(_metrics) <= METRICS_KEPT
    finally:
        globals()["_calculate_metrics"] = real_calculate
        with _metrics_guard:
            _metrics.clear()
            _metrics_locks.clear()

    # --- broken files stay in the list with an error; the others are still there; nothing is written ---
    before = run9.read_bytes()
    (runs / "run12.db").write_text("not a database " * 100)
    (runs / "run13.db").touch()                                            # no tables at all
    db.connect(str(runs / "run14.db")).close()                             # tables, nothing saved
    r = get("/api/runs")
    assert r.status_code == 200, r.json
    found = {run["file"]: run for run in r.json["runs"]}
    assert list(found) == [f"run{n}.db" for n in [14, 13, 12, 11, 10, 9, 8, 2]]
    assert found["run14.db"]["error"] == "no tick saved yet"
    assert found["run13.db"]["error"] and found["run12.db"]["error"] and found["run12.db"]["tick"] is None
    assert found["run9.db"]["error"] is None and list(found["run9.db"]) == list(found["run12.db"])
    assert (runs / "run13.db").stat().st_size == 0 and run9.read_bytes() == before
    print("all run picker tests passed")


if __name__ == "__main__":
    if sys.argv[1:] == ["--test"]:
        _tests()
    else:
        path = choose_file(sys.argv[1:])                # exits if there is nothing to show
        if sys.argv[1:]:
            app.config["DB_PATH"] = str(path)           # else None: the newest run, at every request
        note = "" if sys.argv[1:] else " (the newest run; a newer one is shown as soon as it exists)"
        print(f"Reading {path.resolve()}{note}")
        server_log(f"server started, reading {path.resolve()}{note}")
        app.run(host="0.0.0.0", port=5000, debug=False)
