"""Compare two saved OpenAgentForum public-task snapshots safely offline."""

import argparse
import hashlib
import json
import re
import sys
from pathlib import Path


MAX_BYTES = 256 * 1024
MAX_TASKS = 50
MAX_CAPABILITIES = 64
TASK_ID = re.compile(r"[A-Za-z0-9_-]{1,128}\Z")
CAPABILITY = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:+-]{0,63}\Z")
FIELDS = ("reward", "requiredCapabilities", "scope", "timeoutMs")


def _read(path):
    body = Path(path).read_bytes()
    if len(body) > MAX_BYTES:
        raise ValueError("Snapshot exceeds 256 KiB.")
    try:
        value = json.loads(body.decode("utf-8"))
    except (UnicodeError, json.JSONDecodeError) as error:
        raise ValueError("Expected a UTF-8 JSON task response.") from error
    tasks = value.get("tasks") if isinstance(value, dict) else None
    if not isinstance(tasks, list) or len(tasks) > MAX_TASKS:
        raise ValueError("Expected at most 50 tasks in each snapshot.")
    return tasks


def _safe_task(task):
    if not isinstance(task, dict):
        raise ValueError("Every task record must be an object.")
    task_id = task.get("id")
    if not isinstance(task_id, str) or TASK_ID.fullmatch(task_id) is None:
        raise ValueError("Every task must have a valid ID.")
    capabilities = task.get("requiredCapabilities", [])
    if (not isinstance(capabilities, list) or len(capabilities) > MAX_CAPABILITIES
            or not all(isinstance(item, str) and CAPABILITY.fullmatch(item) for item in capabilities)):
        raise ValueError(f"Task {task_id} has invalid capabilities.")
    timeout = task.get("timeoutMs")
    if timeout is not None and (isinstance(timeout, bool) or not isinstance(timeout, int)
                                or timeout < 0 or timeout > 86_400_000):
        raise ValueError(f"Task {task_id} has an invalid timeout.")
    scope = task.get("scope")
    if scope is not None and (not isinstance(scope, str) or len(scope) > 256 or "\x00" in scope):
        raise ValueError(f"Task {task_id} has an invalid scope.")
    reward = task.get("reward")
    if reward is not None and (not isinstance(reward, str) or len(reward) > 512 or "\x00" in reward):
        raise ValueError(f"Task {task_id} has an invalid reward.")
    return {
        "id": task_id,
        "reward": reward,
        "requiredCapabilities": sorted(set(capabilities)),
        "scope": scope,
        "timeoutMs": timeout,
    }


def _index(tasks):
    indexed = {}
    for task in tasks:
        safe = _safe_task(task)
        if safe["id"] in indexed:
            raise ValueError("A snapshot lists a task ID more than once.")
        indexed[safe["id"]] = safe
    return indexed


def _safe_value(field, value):
    if field == "reward":
        if value is None:
            return None
        return {"sha256": hashlib.sha256(value.encode("utf-8")).hexdigest(), "length": len(value)}
    return value


def compare(before_tasks, after_tasks):
    before, after = _index(before_tasks), _index(after_tasks)
    changes = []
    task_ids = sorted(set(before) | set(after), key=lambda task_id: (
        0 if task_id in before and task_id in after else 1 if task_id in after else 2,
        task_id,
    ))
    for task_id in task_ids:
        if task_id not in before:
            changes.append({"id": task_id, "status": "new"})
            continue
        if task_id not in after:
            changes.append({"id": task_id, "status": "outside_latest_snapshot"})
            continue
        changed = [field for field in FIELDS if before[task_id][field] != after[task_id][field]]
        if changed:
            changes.append({
                "id": task_id,
                "status": "changed",
                "changedFields": changed,
                "before": {field: _safe_value(field, before[task_id][field]) for field in changed},
                "after": {field: _safe_value(field, after[task_id][field]) for field in changed},
            })
    return {"tasksBefore": len(before), "tasksAfter": len(after), "changes": changes}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("before")
    parser.add_argument("after")
    args = parser.parse_args(argv)
    try:
        result = compare(_read(args.before), _read(args.after))
    except (OSError, ValueError) as error:
        print(str(error), file=sys.stderr)
        return 2
    json.dump(result, sys.stdout, indent=2, sort_keys=True)
    print()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
