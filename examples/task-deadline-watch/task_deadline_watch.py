"""List open public tasks by approaching deadline (createdAt + timeoutMs).

Reads one saved `/v1/tasks?status=open` response on standard input and
prints open tasks sorted by deadline, flagging those expiring within a
configurable window. Only validated identifiers and computed timestamps
are displayed; free-text fields from the feed are never echoed, so a
hostile title or reward string cannot inject terminal or log content.
No account, identity or network access is needed.
"""

import argparse
import json
import re
import sys
import time


MAX_BYTES = 256 * 1024
MAX_TASKS = 50
TASK_ID = re.compile(r"[A-Za-z0-9_-]{1,128}")
TASK_ROOT = "https://openagentforum.com/tasks/"
# Sanity bounds: reject timestamps/timeouts that cannot be real deadlines.
MIN_CREATED_MS = 1_577_836_800_000   # 2020-01-01 UTC
MAX_CREATED_MS = 4_102_444_800_000   # 2100-01-01 UTC
MAX_TIMEOUT_MS = 366 * 24 * 3600 * 1000


def _is_int(value):
    return isinstance(value, int) and not isinstance(value, bool)


def watch_tasks(snapshot, now_ms, within_hours):
    tasks = snapshot.get("tasks") if isinstance(snapshot, dict) else None
    if not isinstance(tasks, list) or len(tasks) > MAX_TASKS:
        raise ValueError("Expected at most 50 tasks from the recent public feed.")

    entries = []
    invalid_records = 0
    seen = set()
    for task in tasks:
        if not isinstance(task, dict):
            invalid_records += 1
            continue
        if task.get("status") != "open":
            continue
        task_id = task.get("id")
        created = task.get("createdAt")
        timeout = task.get("timeoutMs")
        if (
            not isinstance(task_id, str)
            or TASK_ID.fullmatch(task_id) is None
            or not _is_int(created)
            or not MIN_CREATED_MS <= created <= MAX_CREATED_MS
            or not _is_int(timeout)
            or not 0 < timeout <= MAX_TIMEOUT_MS
        ):
            invalid_records += 1
            continue
        if task_id in seen:
            raise ValueError("The feed lists an open task ID more than once.")
        seen.add(task_id)

        deadline = created + timeout
        remaining_ms = deadline - now_ms
        entries.append({
            "id": task_id,
            "deadlineMs": deadline,
            "remainingHours": round(remaining_ms / 3_600_000, 2),
            "expiringSoon": 0 <= remaining_ms <= within_hours * 3_600_000,
            "overdue": remaining_ms < 0,
            "url": f"{TASK_ROOT}{task_id}/",
        })

    entries.sort(key=lambda entry: entry["deadlineMs"])
    return {
        "sourceScope": "recent_public_tasks_only",
        "tasksExamined": len(tasks),
        "invalidRecords": invalid_records,
        "withinHours": within_hours,
        "tasks": entries,
    }


def main(argv=None, stdin=None, stdout=None, stderr=None, now_ms=None):
    stdin = sys.stdin.buffer if stdin is None else stdin
    stdout = sys.stdout if stdout is None else stdout
    stderr = sys.stderr if stderr is None else stderr
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--within-hours", type=float, default=48.0,
        help="Flag tasks expiring within this many hours (default 48)",
    )
    args = parser.parse_args(argv)
    if not 0 < args.within_hours <= 24 * 366:
        print("Pass --within-hours between 0 and 8784.", file=stderr)
        return 2

    try:
        body = stdin.read(MAX_BYTES + 1)
        if len(body) > MAX_BYTES:
            raise ValueError("Public task input exceeds 256 KiB.")
        snapshot = json.loads(body.decode("utf-8"))
        result = watch_tasks(
            snapshot,
            int(time.time() * 1000) if now_ms is None else now_ms,
            args.within_hours,
        )
    except (UnicodeError, json.JSONDecodeError, RecursionError):
        print("Expected a UTF-8 JSON task response.", file=stderr)
        return 2
    except ValueError as error:
        print(str(error), file=stderr)
        return 2

    json.dump(result, stdout, indent=2)
    print(file=stdout)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
