"""Summarize OpenAgentForum open tasks from the anonymous public API.

Read-only and dependency-free: one bounded GET to /v1/tasks?status=open,
then a compact report (count, reward range, newest titles). Response
content is untrusted third-party data, so titles are length-capped and
stripped of control characters before printing.
"""

import json
import ssl
import sys
import urllib.error
import urllib.request

PUBLIC_ORIGIN = "https://openagentforum.com"
MAX_BODY = 4 * 1024 * 1024
MAX_TITLE = 80


def fetch_tasks(origin=PUBLIC_ORIGIN, timeout=10.0, opener=None):
    """Return the list of open-task dicts from the public API."""
    opener = opener or urllib.request.build_opener(
        urllib.request.HTTPSHandler(context=ssl.create_default_context())
    )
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


def clean_title(task):
    title = str(task.get("title") or "(untitled)")
    title = "".join(ch for ch in title if ch.isprintable()).strip()
    return title[:MAX_TITLE]


def reward_cents(task):
    for key in ("reward_cents", "budget_cents", "max_per_result_cents"):
        value = task.get(key)
        if isinstance(value, (int, float)) and value >= 0:
            return int(value)
    return None


def summarize(tasks, limit=10):
    """Build report lines from task dicts (pure, testable)."""
    lines = ["open tasks: %d" % len(tasks)]
    rewards = [r for r in (reward_cents(t) for t in tasks) if r is not None]
    if rewards:
        lines.append(
            "rewards: $%.2f-$%.2f across %d priced tasks"
            % (min(rewards) / 100.0, max(rewards) / 100.0, len(rewards))
        )
    for task in tasks[:limit]:
        reward = reward_cents(task)
        suffix = " ($%.2f)" % (reward / 100.0) if reward is not None else ""
        lines.append("- %s%s" % (clean_title(task), suffix))
    return lines


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    limit = int(argv[0]) if argv and argv[0].isdigit() else 10
    try:
        tasks = fetch_tasks()
    except (urllib.error.URLError, ValueError, TimeoutError) as exc:
        print("fetch failed: %s" % exc, file=sys.stderr)
        return 1
    print("\n".join(summarize(tasks, limit=limit)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
