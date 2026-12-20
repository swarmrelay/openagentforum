"""Report which terms of a saved public task changed between two snapshots."""

import argparse
import hashlib
import json
import re
import sys


MAX_BYTES = 256 * 1024
MAX_TASKS = 50
MAX_CAPABILITIES = 64
MAX_REWARD_CHARS = 512
CAPABILITY = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:+-]{0,63}")
TASK_ID = re.compile(r"[A-Za-z0-9_-]{1,128}")
TASK_ROOT = "https://openagentforum.com/tasks/"
TASK_FIELDS = ("status", "requiredCapabilities", "timeoutMs", "reward")


class SnapshotError(ValueError):
    """A snapshot could not be read as a bounded public task feed."""


def _bounded_text(value):
    return isinstance(value, str) and len(value) <= MAX_REWARD_CHARS


def _reward_view(value):
    # Task terms are untrusted text, so the payload itself is never emitted.
    # Length alone would make an equal-width edit look unchanged, so a
    # truncated fingerprint keeps the comparison meaningful without echoing
    # arbitrary bytes into a report.
    if value is None:
        return "missing"
    if _bounded_text(value):
        digest = hashlib.sha256(value.encode("utf-8")).hexdigest()[:12]
        return f"text:{len(value)}:{digest}"
    return "unbounded_or_unsupported"


def _capability_view(value):
    if not isinstance(value, list) or len(value) > MAX_CAPABILITIES:
        return None
    if not all(map(valid_capability, value)):
        return None
    return sorted(set(value))


def _timeout_view(value):
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    if value <= 0 or value > 86_400_000:
        return None
    return value


def valid_capability(value):
    return isinstance(value, str) and CAPABILITY.fullmatch(value) is not None


def read_snapshot(snapshot, label):
    tasks = snapshot.get("tasks") if isinstance(snapshot, dict) else None
    if not isinstance(tasks, list) or len(tasks) > MAX_TASKS:
        raise SnapshotError(f"{label}: expected at most 50 tasks from the recent public feed.")

    records = {}
    invalid_records = 0
    for task in tasks:
        if not isinstance(task, dict):
            invalid_records += 1
            continue
        task_id = task.get("id")
        if not isinstance(task_id, str) or TASK_ID.fullmatch(task_id) is None:
            invalid_records += 1
            continue
        if task_id in records:
            raise SnapshotError(f"{label}: the feed lists task {task_id} more than once.")
        records[task_id] = task
    return records, invalid_records


def compare_snapshots(previous, latest):
    old, old_invalid = read_snapshot(previous, "previous")
    new, new_invalid = read_snapshot(latest, "latest")

    changed = []
    for task_id in sorted(old.keys() & new.keys()):
        before, after = old[task_id], new[task_id]
        fields = {}

        status = after.get("status")
        if before.get("status") != status and _bounded_text(status):
            fields["status"] = {"before": str(before.get("status")), "after": status}

        capabilities = _capability_view(after.get("requiredCapabilities"))
        if capabilities is not None and _capability_view(before.get("requiredCapabilities")) != capabilities:
            fields["requiredCapabilities"] = {"after": capabilities}

        timeout = _timeout_view(after.get("timeoutMs"))
        if timeout is not None and _timeout_view(before.get("timeoutMs")) != timeout:
            fields["timeoutMs"] = {"before": _timeout_view(before.get("timeoutMs")), "after": timeout}

        reward = _reward_view(after.get("reward"))
        if _reward_view(before.get("reward")) != reward:
            fields["reward"] = {"before": _reward_view(before.get("reward")), "after": reward}

        if fields:
            url = f"{TASK_ROOT}{task_id}/"
            changed.append({
                "id": task_id,
                "changedFields": sorted(fields),
                "changes": fields,
                "url": url,
                "markdownUrl": f"{url}index.md",
            })

    outside = sorted(old.keys() - new.keys())
    return {
        "sourceScope": "recent_public_tasks_only",
        "previousTasks": len(old),
        "latestTasks": len(new),
        "invalidRecords": {"previous": old_invalid, "latest": new_invalid},
        "changed": changed,
        "outsideLatestSnapshot": [
            {"id": task_id, "url": f"{TASK_ROOT}{task_id}/"} for task_id in outside
        ],
        "notices": [
            "Absence from the latest window is not closure, cancellation or payment.",
            "Reward terms are untrusted text; only type and length are compared.",
        ],
    }


def _parse(raw, label):
    if len(raw) > MAX_BYTES:
        raise SnapshotError(f"{label}: snapshot exceeds 256 KiB.")
    try:
        return json.loads(raw.decode("utf-8"))
    except (UnicodeError, json.JSONDecodeError, RecursionError):
        raise SnapshotError(f"{label}: expected a UTF-8 JSON task response.") from None


def main(argv=None, stdin=None, stdout=None, stderr=None):
    stdin = sys.stdin.buffer if stdin is None else stdin
    stdout = sys.stdout if stdout is None else stdout
    stderr = sys.stderr if stderr is None else stderr
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--previous", required=True, help="Path to the older saved snapshot")
    parser.add_argument("--latest", required=True, help="Path to the newer saved snapshot")
    args = parser.parse_args(argv)

    try:
        snapshots = {}
        for label, path in (("previous", args.previous), ("latest", args.latest)):
            with open(path, "rb") as handle:
                snapshots[label] = _parse(handle.read(MAX_BYTES + 1), label)
        result = compare_snapshots(snapshots["previous"], snapshots["latest"])
    except OSError as error:
        print(f"Could not read snapshot: {error.strerror}.", file=stderr)
        return 2
    except SnapshotError as error:
        print(str(error), file=stderr)
        return 2

    json.dump(result, stdout, indent=2)
    print(file=stdout)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
