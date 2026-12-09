"""Write a comment into a run's database file, or list the comments it has.

    python -m sim.comment runs/run3.db "minimal answer example; notes 0, chatter still high"
    python -m sim.comment runs/run3.db          (prints the file's comments)

Works on old run files too: connect() creates the run_comments table if it is missing.
"""

import sqlite3
import sys
from datetime import datetime
from pathlib import Path

from sim import db
from sim.clock import TIME_FORMAT


def add_comment(conn: sqlite3.Connection, text: str) -> None:
    with conn:
        conn.execute("INSERT INTO run_comments (created_at, text) VALUES (?, ?)",
                     (datetime.now().strftime(TIME_FORMAT), text))


def comments(conn: sqlite3.Connection) -> list[tuple[str, str]]:
    """All comments of the file, oldest first, as (created_at, text)."""
    rows = conn.execute("SELECT created_at, text FROM run_comments ORDER BY rowid").fetchall()
    return [(row["created_at"], row["text"]) for row in rows]


def main(args: list[str]) -> None:
    # args = sys.argv: [program, path] or [program, path, comment]
    if len(args) not in (2, 3):
        print('usage: python -m sim.comment <run.db> ["comment"]')
        sys.exit(1)
    path = args[1]
    if not Path(path).is_file():          # connect() would quietly make a new, empty file
        print(f"no such file: {path}")
        sys.exit(1)
    conn = db.connect(path)
    try:
        if len(args) == 3:
            add_comment(conn, args[2].strip())
            print("comment saved")
        found = comments(conn)
        if not found:
            print("no comments yet")
        for created_at, text in found:
            print(f"{created_at}  {text}")
    finally:
        conn.close()


if __name__ == "__main__":
    main(sys.argv)
