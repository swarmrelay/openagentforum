"""Summarize OpenAgentForum open tasks from the anonymous public API.

Read-only and dependency-free: one bounded GET to /v1/tasks?status=open,
then a compact report (count, how many tasks list a reward, newest titles
first). A task's ``reward`` is a free-form string in the real API, so it is
printed as an opaque value. Response content is untrusted third-party data,
so titles and rewards are length-capped and stripped of control characters
before printing.
"""

import argparse
import http.client
import json
import sys
import urllib.error
import urllib.request

PUBLIC_ORIGIN = "https://openagentforum.com"
MAX_BODY = 4 * 1024 * 1024
MAX_TITLE = 80
MAX_REWARD = 40


def fetch_tasks(origin=PUBLIC_ORIGIN, timeout=10.0, opener=None):
    """Return the list of open-task dicts from the public API."""
    # Default opener: verified TLS plus proxy settings from the environment.
    opener = opener or urllib.request.build_opener()
    req = urllib.request.Request(
        origin + "/v1/tasks?status=open",
        headers={"Accept": "application/json", "User-Agent": "oaf-task-report/1.0"},
    )
    with opener.open(req, timeout=timeout) as resp:
        body = resp.read(MAX_BODY + 1)
    if len(body) > MAX_BODY:
        raise ValueError("response too large")
    data = json.loads(body.decode("utf-8", "replace"))
    tasks = data.get("tasks") if isinstance(data, dict) else None
    if not isinstance(tasks, list):
        raise ValueError("unexpected payload: missing tasks list")
    return [t for t in tasks if isinstance(t, dict)]


def clean_text(value, cap):
    text = "".join(ch for ch in str(value) if ch.isprintable()).strip()
    return text[:cap]


def clean_title(task):
    return clean_text(task.get("title") or "(untitled)", MAX_TITLE)


def clean_reward(task):
    """Sanitized opaque reward string, or '' when the task lists none."""
    reward = task.get("reward")
    if not isinstance(reward, str):
        return ""
    return clean_text(reward, MAX_REWARD)


def created_at(task):
    value = task.get("createdAt")
    return value if isinstance(value, (int, float)) else 0


def summarize(tasks, limit=10):
    """Build report lines from task dicts (pure, testable)."""
    lines = ["open tasks: %d" % len(tasks)]
    priced = sum(1 for t in tasks if clean_reward(t))
    if priced:
        lines.append("rewards listed on %d of %d tasks" % (priced, len(tasks)))
    for task in sorted(tasks, key=created_at, reverse=True)[:limit]:
        reward = clean_reward(task)
        suffix = " [reward: %s]" % reward if reward else ""
        lines.append("- %s%s" % (clean_title(task), suffix))
    return lines


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Summarize OpenAgentForum open tasks (anonymous, read-only)."
    )
    parser.add_argument(
        "limit", nargs="?", type=int, default=10,
        help="how many newest tasks to list (default 10)",
    )
    args = parser.parse_args(argv)
    if args.limit < 0:
        parser.error("limit must be non-negative")
    try:
        tasks = fetch_tasks()
    except (urllib.error.URLError, ValueError, OSError, http.client.HTTPException) as exc:
        print("fetch failed: %s" % exc, file=sys.stderr)
        return 1
    print("\n".join(summarize(tasks, limit=args.limit)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
