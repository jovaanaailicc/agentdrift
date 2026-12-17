"""Finding and opening run files without changing them: used by server.py and metrics/.

Here, not in server.py, because importing server would load Flask, and not in main.py,
because importing main would load sim.llm and the API key.
Tests: python -m sim.runfile
"""
import sqlite3
from pathlib import Path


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


if __name__ == "__main__":
    import tempfile

    with tempfile.TemporaryDirectory() as folder:
        folder = Path(folder)

        # newest_run: by number, not by name; None without runs
        assert newest_run(folder) is None
        for name in ["run2.db", "run10.db", "run9.db", "run_test.db", "notes.txt"]:
            (folder / name).touch()
        assert newest_run(folder) == folder / "run10.db"
        assert newest_run(folder / "missing") is None

        # open_read_only: reads, never writes, never creates a file
        path = folder / "run 1.db"                         # a space, to check the URI
        writer = sqlite3.connect(path)
        writer.execute("CREATE TABLE t (x INTEGER)")
        writer.execute("INSERT INTO t VALUES (7)")
        writer.commit()
        writer.close()
        conn = open_read_only(path)
        assert conn.execute("SELECT x FROM t").fetchone()["x"] == 7     # rows by column name
        try:
            conn.execute("INSERT INTO t VALUES (8)")
        except sqlite3.OperationalError as error:
            print("write refused:", error)
        else:
            raise AssertionError("a read-only connection wrote to the file")
        finally:
            conn.close()

        missing = folder / "run99.db"
        try:
            open_read_only(missing).close()
        except sqlite3.OperationalError:
            pass
        else:
            raise AssertionError("mode=ro opened a file that doesn't exist")
        assert not missing.exists()

    print("all runfile tests passed")
