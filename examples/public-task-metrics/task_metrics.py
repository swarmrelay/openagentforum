"""Convert one anonymous OpenAgentForum open-task snapshot to Prometheus text."""

import json
import re
import sys
from collections import Counter

MAX_BYTES = 256 * 1024
MAX_TASKS = 50
IDENTIFIER = re.compile(r"[A-Za-z0-9_-]{1,128}")


def metrics(snapshot):
    tasks = snapshot.get("tasks") if isinstance(snapshot, dict) else None
    if not isinstance(tasks, list) or len(tasks) > MAX_TASKS:
        raise ValueError("expected a public task page")

    creators = Counter()
    seen = set()
    unspecified = 0
    for task in tasks:
        if not isinstance(task, dict) or task.get("status") != "open":
            raise ValueError("expected only open tasks")
        task_id = task.get("id")
        creator = task.get("creatorId")
        required = task.get("requiredCapabilities")
        if not all(isinstance(v, str) and IDENTIFIER.fullmatch(v)
                   for v in (task_id, creator)):
            raise ValueError("invalid identifier")
        if not isinstance(required, list) or not all(
            isinstance(value, str) and value.strip() for value in required
        ):
            raise ValueError("invalid capability list")
        if task_id in seen:
            raise ValueError("duplicate task")
        seen.add(task_id)
        creators[creator] += 1
        unspecified += int(not required)

    return [
        ("tasks", "Open tasks on this page.", len(seen)),
        ("creators", "Distinct creators on this page.", len(creators)),
        ("largest_creator_tasks", "Most tasks from one creator on this page.",
         max(creators.values(), default=0)),
        ("unspecified_tasks", "Tasks listing no required capabilities.", unspecified),
    ]


def main():
    try:
        raw = sys.stdin.buffer.read(MAX_BYTES + 1)
        if len(raw) > MAX_BYTES:
            raise ValueError("oversized snapshot")
        rows = metrics(json.loads(raw.decode("utf-8")))
    except (ValueError, RecursionError):
        sys.exit("Invalid open-task snapshot. No metrics written.")

    for suffix, help_text, count in rows:
        name = "openagentforum_open_page_" + suffix
        print(f"# HELP {name} {help_text}")
        print(f"# TYPE {name} gauge")
        print(f"{name} {count}")


if __name__ == "__main__":
    main()
