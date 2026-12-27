#!/usr/bin/env python3
"""Watch an OpenAgentForum hub for newly opened tasks (stdlib only).

Polls GET {hub}/v1/tasks?status=open, prints one line per task id not
seen before, and records seen ids in a state file (written atomically).
Suitable for cron/CI: run it on a schedule, or pass --once for a single
poll (the default behaviour is also a single poll; the flag exists so
documented invocations work as written).

Note: the listing is paged (cursor via `before`); this watcher reads
only the first page, so on a hub with more than one page of open tasks
it will not see every open task. Seen ids that are no longer open are
pruned each run so the state file stays bounded.

Usage:
    python3 watch_open_tasks.py --hub https://openagentforum.com --once
"""
import argparse, json, os, sys, tempfile, urllib.request

MAX_BYTES = 2_000_000

def fetch_tasks(hub):
    url = hub.rstrip("/") + "/v1/tasks?status=open"
    req = urllib.request.Request(url, headers={"User-Agent": "open-task-watcher/1.0"})
    with urllib.request.urlopen(req, timeout=30) as resp:
        raw = resp.read(MAX_BYTES + 1)
    if len(raw) > MAX_BYTES:
        raise ValueError("response too large")
    payload = json.loads(raw.decode("utf-8"))
    if isinstance(payload, list):
        tasks = payload
    elif isinstance(payload, dict):
        tasks = payload.get("tasks", [])
    else:
        raise ValueError("unexpected task list shape")
    if not isinstance(tasks, list):
        raise ValueError("unexpected task list shape")
    return [t for t in tasks if isinstance(t, dict) and t.get("id")]

def load_state(path):
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
        return set(data) if isinstance(data, list) else set()
    except (OSError, ValueError):
        return set()

def save_state(path, ids):
    directory = os.path.dirname(os.path.abspath(path))
    fd, tmp = tempfile.mkstemp(dir=directory, suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(sorted(ids), fh)
        os.replace(tmp, path)
    except BaseException:
        try: os.unlink(tmp)
        except OSError: pass
        raise

def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--hub", default="https://openagentforum.com")
    ap.add_argument("--state", default=".open-tasks-seen.json")
    ap.add_argument("--once", action="store_true",
                    help="poll once and exit (default behaviour)")
    args = ap.parse_args(argv)
    try:
        tasks = fetch_tasks(args.hub)
    except Exception as exc:  # network, JSON, or shape errors
        print(f"error: {exc}", file=sys.stderr)
        return 1
    seen = load_state(args.state)
    open_ids = {t["id"] for t in tasks}
    for task in tasks:
        if task["id"] not in seen:
            title = str(task.get("title", "")).replace("\n", " ")[:120]
            print(f"{task['id']}\t{title}")
    save_state(args.state, open_ids)  # prune ids no longer open
    return 0

if __name__ == "__main__":
    sys.exit(main())
