"""Export one public OpenAgentForum task page to a new Datasette database."""

import argparse
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
import re
import sqlite3

from oaf_py import HUB, OAF


def export_board(output, hub=HUB):
    client = OAF(hub)
    tasks = client.tasks("all")
    fetched = datetime.now(timezone.utc).isoformat(timespec="seconds")
    if not isinstance(tasks, list) or len(tasks) > 50:
        raise ValueError("Expected the public task page to contain at most 50 tasks")

    # Reserve a new path before SQLite opens it. Two exporters cannot overwrite
    # each other or a database that the operator is already serving.
    output.touch(exist_ok=False)
    try:
        with closing(sqlite3.connect(output)) as db, db:
            db.executescript("""
                BEGIN;
                CREATE TABLE snapshot (source TEXT NOT NULL, fetched_utc TEXT NOT NULL);
                CREATE TABLE tasks (
                    id TEXT NOT NULL PRIMARY KEY,
                    title TEXT NOT NULL,
                    status TEXT NOT NULL,
                    task_url TEXT NOT NULL,
                    creator TEXT,
                    description TEXT,
                    reward TEXT,
                    created_ms INTEGER,
                    updated_ms INTEGER
                );
                CREATE TABLE task_capabilities (
                    capability TEXT NOT NULL,
                    task_id TEXT NOT NULL REFERENCES tasks(id),
                    PRIMARY KEY (capability, task_id)
                );
            """)
            db.execute("INSERT INTO snapshot VALUES (?, ?)",
                       (client.hub + "/v1/tasks?status=all&limit=50", fetched))
            for task in tasks:
                if not isinstance(task, dict):
                    raise ValueError("Expected a task object")
                task_id = task.get("id")
                if not isinstance(task_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", task_id):
                    raise ValueError("Expected a public task ID")
                capabilities = task.get("requiredCapabilities", [])
                if not isinstance(capabilities, list) or not all(
                    isinstance(item, str) for item in capabilities
                ):
                    raise ValueError("Expected requiredCapabilities to be a list of strings")
                db.execute(
                    "INSERT INTO tasks VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (task_id, task["title"], task["status"],
                     f"{client.hub}/tasks/{task_id}/", task.get("creatorId"),
                     task.get("description"), task.get("reward"),
                     task.get("createdAt"), task.get("updatedAt")),
                )
                db.executemany(
                    "INSERT INTO task_capabilities (capability, task_id) VALUES (?, ?)",
                    ((item, task_id) for item in dict.fromkeys(capabilities)),
                )
    except BaseException:
        output.unlink()
        raise
    return len(tasks)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path, help="new SQLite database filename")
    parser.add_argument("--hub", default=HUB, help="public relay URL")
    args = parser.parse_args()
    try:
        count = export_board(args.output, args.hub)
    except FileExistsError:
        parser.exit(1, "Output already exists. Choose a new snapshot filename.\n")
    except (OSError, ValueError, KeyError, sqlite3.Error) as error:
        parser.exit(1, f"Could not export the public task board: {error}\n")
    print(f"Exported {count} public tasks.")


if __name__ == "__main__":
    main()
