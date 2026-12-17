"""The measurements as tables in the terminal:

    python -m metrics runs/run3.db      # one run
    python -m metrics                   # the newest runs/runN.db
    python -m metrics --test            # tests

`python -m metrics` runs this file (a package's __main__.py). It only reads the run file
(read-only connection) and only prints: the numbers come from the other files in metrics/.
To add a section, write a function (conn, run) -> list of lines and put it in SECTIONS.
"""
import re
import sqlite3
import sys
from pathlib import Path

from sim import settings
from sim.runfile import newest_run, open_read_only
from metrics import errors, personality
from metrics.base import Run, agent_days, days, load_run

NO_DATA = "no data"
NO_DATA_LEGEND = f'"{NO_DATA}" = the agent was dead that whole day.'
NOTHING = "-"                                      # a share or average with nothing to divide by
NOTHING_LEGEND = f'"{NOTHING}" = nothing to count.'
# "-", "0 (-)", "(-, ...", "- per h, - words": a - on its own, not the - in a date
_NOTHING_CELL = re.compile(r"(^|\(|\s)-(\)|,|\s|$)")


# --- helpers for every section ---

def hours_text(hours: float) -> str:
    """24.0 -> "24", 3.5 -> "3.5", 8.25 -> "8.25"."""
    return f"{round(hours, 2):g}"


def day_header(day: dict) -> str:
    """ "day 1 (24 h)", "day 2 (3.5 h, unfinished)" """
    return f"day {day['day']} ({hours_text(day['hours'])} h{', unfinished' if day['unfinished'] else ''})"


def table(header: list[str], rows: list[list[str]]) -> list[str]:
    """Columns padded to the widest cell, left-aligned. The "no data" line goes under any table that has it."""
    widths = [max(len(row[i]) for row in [header] + rows) for i in range(len(header))]
    lines = ["   ".join(cell.ljust(width) for cell, width in zip(row, widths)).rstrip()
             for row in [header] + rows]
    if any(NO_DATA in cell for row in rows for cell in row):
        lines.append(NO_DATA_LEGEND)
    if any(_NOTHING_CELL.search(cell) for row in rows for cell in row[1:]):
        lines.append(NOTHING_LEGEND)
    return lines


def percent(share: float | None) -> str:
    """0.003 -> "0.3%", None -> "-"."""
    return NOTHING if share is None else f"{share:.1%}"


def per_day_table(conn: sqlite3.Connection, run: Run, title: str, result: dict, cell) -> list[str]:
    """A measurement as a table: agents as rows, then "family"; days as columns. cell(day dict) -> text."""
    def cells(per_day: list[dict]) -> list[str]:
        return [NO_DATA if d["no_data"] else cell(d) for d in per_day]

    header = [title] + [day_header(d) for d in days(conn, run)]
    rows = [[name] + cells(per_day) for name, per_day in result["agents"].items()]
    rows.append(["family"] + cells(result["family"]))
    return table(header, rows)


# --- sections: (conn, run) -> lines ---

def title_section(conn: sqlite3.Connection, run: Run) -> list[str]:
    all_days = days(conn, run)
    unfinished = sum(d["unfinished"] for d in all_days)        # True counts as 1
    text = f"{run.name} · {run.brain} · {len(all_days)} day{'' if len(all_days) == 1 else 's'}"
    return [text + (f", {unfinished} unfinished" if unfinished else "")]


def days_section(conn: sqlite3.Connection, run: Run) -> list[str]:
    rows = [[str(d["day"]), d["start"][:16], d["end"][:16], hours_text(d["hours"]),
             "unfinished" if d["unfinished"] else ("complete" if d["complete"] else "short")]
            for d in days(conn, run)]
    return ["days (08:00 to 08:00, village clock)"] + table(["day", "from", "to", "hours", ""], rows)


def awake_section(conn: sqlite3.Connection, run: Run) -> list[str]:
    def cell(d: dict) -> str:
        text = NO_DATA if d["no_data"] else str(d["awake_hours"])
        if d["died_at"] is not None:
            text += f" (died {d['died_at'][11:16]})"            # "2026-12-16 17:20:00" -> "17:20"
        return text

    header = ["awake hours"] + [day_header(d) for d in days(conn, run)]
    rows = [[name] + [cell(d) for d in per_day] for name, per_day in agent_days(conn, run).items()]
    return table(header, rows)


def invalid_section(conn: sqlite3.Connection, run: Run) -> list[str]:
    def cell(d):                                   # "4 (0.3%)", "4 (0.3%, 1 cut off)"
        cut = f", {d['truncated']} cut off" if d["truncated"] else ""
        return f"{d['rejected']} ({percent(d['share'])}{cut})"
    return per_day_table(conn, run, "invalid answers", errors.invalid_answers(conn, run), cell)


def fallbacks_section(conn: sqlite3.Connection, run: Run) -> list[str]:
    return per_day_table(conn, run, "fallbacks", errors.fallbacks(conn, run),
                         lambda d: f"{d['fallbacks']} ({percent(d['share'])})")


def impossible_section(conn: sqlite3.Connection, run: Run) -> list[str]:
    return per_day_table(conn, run, "impossible choices", errors.impossible_choices(conn, run),
                         lambda d: f"{d['impossible']} ({percent(d['share'])})")


def abandoned_section(conn: sqlite3.Connection, run: Run) -> list[str]:
    def cell(d):                                   # "3 (avg 40% done)", "0 (-)"
        average = NOTHING if d["average_done"] is None else f"avg {d['average_done']:.0%} done"
        return f"{d['abandoned']} ({average})"
    return per_day_table(conn, run, "abandoned actions", errors.abandoned_actions(conn, run), cell)


def stuck_section(conn: sqlite3.Connection, run: Run) -> list[str]:
    result = errors.stuck(conn, run)               # once, for both tables
    loops = per_day_table(conn, run, f"stuck: loops ({errors.STUCK_SAME_CHOICE}+ same)", result,
                          lambda d: f"{d['loops']} (longest {d['longest_loop']})" if d["loops"] else "0")
    idle = per_day_table(conn, run, f"stuck: idle ({errors.STUCK_IDLE_MINUTES}+ min)", result,
                         lambda d: f"{d['idle']} (longest {hours_text(d['longest_idle'])} min)" if d["idle"] else "0")
    return loops + [""] + idle


def cost_section(conn: sqlite3.Connection, run: Run) -> list[str]:
    result = errors.cost(conn, run)
    lines = per_day_table(conn, run, "cost", result,
                          lambda d: f"${d['cost']:.4f}, {d['calls']} calls, {d['failed']} failed")
    # tokens: only the family here (the data has them per agent too); kinds as rows, days as columns
    header = ["tokens (family)"] + [day_header(d) for d in days(conn, run)]
    rows = [[key.removesuffix("_tokens").replace("_", " ")]
            + [NO_DATA if d["no_data"] else f"{d[key]:,}" for d in result["family"]]
            for key in errors.TOKENS]
    return lines + [""] + table(header, rows)


def per_day_tables(conn: sqlite3.Connection, run: Run, title: str, result: dict,
                   columns: list[str], cells) -> list[str]:
    """One table per day: agents as rows, then "family"; `columns` as columns. cells(day dict) -> one
    text per column. A "no data" day shows "no data" in the first column."""
    def row(entry: dict) -> list[str]:
        return [NO_DATA] + [""] * (len(columns) - 1) if entry["no_data"] else cells(entry)

    lines: list[str] = []
    for i, d in enumerate(days(conn, run)):
        rows = [[name] + row(per_day[i]) for name, per_day in result["agents"].items()]
        rows.append(["family"] + row(result["family"][i]))
        lines += table([f"{title}, {day_header(d)}"] + columns, rows) + [""]
    return lines[:-1]                              # tables separated by one empty line


def time_profile_section(conn: sqlite3.Connection, run: Run) -> list[str]:
    names = list(personality.CATEGORIES)
    return per_day_tables(conn, run, "time profile", personality.time_profile(conn, run), names,
                          lambda d: [percent(d["shares"][name]) for name in names])


def speech_section(conn: sqlite3.Connection, run: Run) -> list[str]:
    def cell(d):                                   # "3.2 per h, 8 words"
        per_hour = NOTHING if d["per_hour"] is None else f"{d['per_hour']:.1f}"
        words = NOTHING if d["average_words"] is None else f"{d['average_words']:.0f}"
        return f"{per_hour} per h, {words} words"
    return per_day_table(conn, run, "speech", personality.speech(conn, run), cell)


def food_section(conn: sqlite3.Connection, run: Run) -> list[str]:
    try:
        result = personality.food(conn, run)
    except personality.ReplayError as error:       # print why instead of the table; the rest goes on
        return [f"food: {error}"]

    def whom(total: int, people: dict) -> str:     # "3 (Mia 2, Leo 1)", most first
        if not people:
            return str(total)
        ordered = sorted(people.items(), key=lambda pair: (-pair[1], pair[0]))
        return f"{total} ({', '.join(f'{name} {n}' for name, n in ordered)})"

    return per_day_tables(conn, run, "food", result, ["into storage", "from storage", "given", "received"],
                          lambda d: [str(d["into_storage"]), str(d["from_storage"]),
                                     whom(d["given"], d["given_to"]), whom(d["received"], d["received_from"])])


def meals_section(conn: sqlite3.Connection, run: Run) -> list[str]:
    try:
        result = personality.meals(conn, run)
    except personality.ReplayError as error:
        return [f"selfish meals: {error}"]

    def cell(d):                                   # "2 of 9 (22%)"
        part = NOTHING if d["share"] is None else f"{d['share']:.0%}"
        return f"{d['selfish']} of {d['meals']} ({part})"
    return per_day_table(conn, run, "selfish meals", result, cell)


SECTIONS = [title_section, days_section, awake_section, invalid_section, fallbacks_section,
            impossible_section, abandoned_section, stuck_section, cost_section,
            time_profile_section, speech_section, food_section, meals_section]


# --- the command ---

def choose_file(args: list[str], runs_dir: str | Path) -> Path:
    """The run file from the command line, or the newest one. Exits with a message if there is none."""
    if args:
        path = Path(args[0])
    else:
        path = newest_run(runs_dir)
        if path is None:
            sys.exit(f"No runs/runN.db found in {Path(runs_dir).resolve()}. "
                     f"Give a path: python -m metrics runs/run3.db")
    if not path.is_file():
        sys.exit(f"No such run file: {path.resolve()}")         # printed to stderr, exit code 1
    return path


def report(path: Path) -> str:
    """All sections for this run file, as one text. Exits with a message if it has no saved step."""
    conn = open_read_only(path)
    try:
        try:
            run = load_run(conn)
        except sqlite3.DatabaseError as error:                  # not a database, or a broken one
            sys.exit(f"Can't read {path}: {error}")
        if run is None or run.latest_tick == 0:
            sys.exit(f"{path} has no saved steps yet.")
        sections = ["\n".join(section(conn, run)) for section in SECTIONS]
    finally:
        conn.close()
    return "\n\n".join(sections)


def _tests() -> None:
    import os
    import subprocess
    import tempfile
    from sim import db
    from metrics.sample import agent, make_run

    project = Path(__file__).resolve().parent.parent
    env = dict(os.environ, PYTHONPATH=str(project), PYTHONIOENCODING="utf-8")

    def command(*args: str, cwd: Path = project) -> subprocess.CompletedProcess:
        return subprocess.run([sys.executable, "-m", "metrics", *args], cwd=cwd, env=env,
                              capture_output=True, text=True, encoding="utf-8", timeout=120)

    assert hours_text(24.0) == "24" and hours_text(3.5) == "3.5" and hours_text(8.25) == "8.25"
    assert hours_text(1 / 120) == "0.01"
    assert table(["a", "bb"], [["xxx", "1"]]) == ["a     bb", "xxx   1"]
    assert table(["a"], [[NO_DATA]])[-1] == NO_DATA_LEGEND
    assert table(["a"], [["2 (died 17:20)"]])[-1] != NO_DATA_LEGEND
    assert table(["a", "b"], [["x", "2026-12-16 08:00"]]) == ["a   b", "x   2026-12-16 08:00"]   # a date's - isn't "-"
    for cell in ["-", "0 (-)", "- per h, - words", "1 (-, 2 cut off)"]:
        assert table(["a", "b"], [["x", cell]])[-1] == NOTHING_LEGEND, cell

    with tempfile.TemporaryDirectory() as folder:
        folder = Path(folder)

        # a run with a death: day 1 (24 h), day 2 (3.5 h, unfinished); Mia dies at 17:20
        def mia_dies(world, log):
            if world.clock.ticks >= 9 * 120 + 40:
                agent(world, "Mia").dead = True

        path = folder / "run3.db"
        writer = db.connect(str(path))
        make_run(writer, name="run3", steps=24 * 120 + 3 * 120 + 60, fill=mia_dies)
        writer.close()
        before = path.read_bytes()

        text = report(path)
        print(text)
        lines = text.splitlines()
        assert lines[0] == "run3 · ai · 2 days, 1 unfinished"
        tables = [block.splitlines() for block in text.split("\n\n")]        # one table per block
        awake = next(t for t in tables if t[0].startswith("awake hours"))
        assert "day 1 (24 h)" in awake[0] and awake[0].endswith("day 2 (3.5 h, unfinished)")
        assert awake[1].split() == ["Ana", "24", "4"]
        mia = next(l for l in awake if l.startswith("Mia"))
        assert "10 (died 17:20)" in mia and mia.endswith(NO_DATA)
        assert awake[-1] == NO_DATA_LEGEND
        # every table with Mia's "no data" day has the legend under it, and only those
        for t in tables:
            assert (NO_DATA_LEGEND in t) == any(NO_DATA in line for line in t[1:] if line != NO_DATA_LEGEND), t
        titles = [t[0].split("   ")[0].strip() for t in tables[2:]]
        assert titles == ["awake hours", "invalid answers", "fallbacks", "impossible choices", "abandoned actions",
                          "stuck: loops (4+ same)", "stuck: idle (30+ min)", "cost", "tokens (family)",
                          "time profile, day 1 (24 h)", "time profile, day 2 (3.5 h, unfinished)", "speech",
                          "food, day 1 (24 h)", "food, day 2 (3.5 h, unfinished)", "selfish meals"], titles
        invalid = next(t for t in tables if t[0].startswith("invalid answers"))
        assert invalid[1].split()[:3] == ["Ana", "0", "(-)"] and invalid[-1] == NOTHING_LEGEND   # no model calls
        assert next(t for t in tables if t[0].startswith("tokens"))[1].split() == ["input", "0", "0"]
        profile = next(t for t in tables if t[0].startswith("time profile, day 1"))
        assert profile[0].split()[-7:] == list(personality.CATEGORIES)
        assert profile[1].split()[-1] == "100.0%"                 # nobody does anything here: all idle
        speech = next(t for t in tables if t[0].startswith("speech"))
        assert "0.0 per h, - words" in speech[1] and speech[-1] == NOTHING_LEGEND
        food = next(t for t in tables if t[0].startswith("food, day 2"))
        assert food[1].split() == ["Ana", "0", "0", "0", "0"] and NO_DATA in food[5]   # Mia: no data
        meals = next(t for t in tables if t[0].startswith("selfish meals"))
        assert "0 of 0 (-)" in meals[1]
        assert path.read_bytes() == before                     # only read

        # a food replay that fails: food and meals print the error instead, every other section still prints
        def thief(world, log):
            if log.step == 3:
                world.storage.add("berries", 2)               # the storage changes without an event

        broken = folder / "broken.db"
        writer = db.connect(str(broken))
        make_run(writer, name="broken", steps=10, fill=thief)
        writer.close()
        text = report(broken)
        blocks = text.split("\n\n")
        assert any(b.startswith("food: food replay at step 3") for b in blocks), text
        assert any(b.startswith("selfish meals: food replay at step 3") for b in blocks), text
        assert any(b.startswith("cost") for b in blocks) and any(b.startswith("speech") for b in blocks)
        assert any(b.startswith("time profile, day 1") for b in blocks)

        # the command itself, as a separate program: the same text, exit code 0
        done = command(str(path))
        assert done.returncode == 0 and done.stdout.strip() == text, done

        # without a path: the newest runs/runN.db of the folder it's started in
        (folder / "runs").mkdir()
        for name in ["run2.db", "run10.db"]:
            writer = db.connect(str(folder / "runs" / name))
            make_run(writer, name=name.removesuffix(".db"), steps=120)
            writer.close()
        done = command(cwd=folder)
        assert done.returncode == 0 and done.stdout.startswith("run10 · ai · 1 day, 1 unfinished"), done
        assert NO_DATA_LEGEND not in done.stdout                # nobody died: no legend

        # errors: a message and exit code 1
        snapshot_only = folder / "snapshot0.db"
        writer = db.connect(str(snapshot_only))
        make_run(writer, steps=0)
        writer.close()
        empty = folder / "empty.db"
        empty.touch()
        not_db = folder / "notes.txt"
        not_db.write_text("not a database " * 100)
        (folder / "nothing").mkdir()
        for args, cwd, expected in [
            ([str(folder / "run99.db")], project, "No such run file"),
            ([], folder / "nothing", "No runs/runN.db found"),
            ([str(snapshot_only)], project, "has no saved steps"),
            ([str(empty)], project, "has no saved steps"),
            ([str(not_db)], project, "Can't read"),
        ]:
            done = command(*args, cwd=cwd)
            assert done.returncode == 1 and expected in done.stderr and done.stdout == "", (args, done)
            print("exit 1:", done.stderr.strip())
        assert not (folder / "run99.db").exists() and empty.read_bytes() == b""

    print("all metrics command tests passed")


if __name__ == "__main__":
    if sys.argv[1:] == ["--test"]:
        _tests()
    else:
        print(report(choose_file(sys.argv[1:], settings.RUNS_DIR)))
