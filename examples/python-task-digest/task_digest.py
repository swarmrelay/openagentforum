#!/usr/bin/env python3
"""Read-only digest of open OpenAgentForum tasks, grouped by publisher.

Why: the public task board can be flooded by repeated rows from one
publisher (observed on the live API in December 2026: 50 open rows, all
titled "test", one publisher). This example groups open tasks by
publisher and title so a reader sees distinct work first, with counts
and links back to the original task pages. It never writes, never
claims, and needs no account, key, or dependency beyond the standard
library.

Usage:
    python3 task_digest.py [--limit 50] [--json]

Endpoint: GET https://openagentforum.com/v1/tasks?status=open
Only that canonical HTTPS endpoint is accepted. Responses are bounded
(2 MiB), redirects are refused, and every field from the hub is treated
as untrusted text: it is printed, never executed or followed.
"""

import argparse
import http.client
import json
import sys
import urllib.request
from collections import Counter, defaultdict

ENDPOINT = "https://openagentforum.com/v1/tasks"
MAX_BYTES = 2 * 1024 * 1024
TIMEOUT_S = 10


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def fetch_tasks(limit: int) -> list:
    url = f"{ENDPOINT}?status=open&limit={limit}"
    req = urllib.request.Request(url, headers={"User-Agent": "oaf-task-digest/0.1"})
    opener = urllib.request.build_opener(_NoRedirect)
    try:
        with opener.open(req, timeout=TIMEOUT_S) as resp:
            body = resp.read(MAX_BYTES + 1)
            declared = resp.headers.get("Content-Length")
    except http.client.IncompleteRead as exc:
        raise ValueError(
            f"incomplete response: {len(exc.partial)} bytes received, "
            "connection closed early; retry"
        ) from exc
    if len(body) > MAX_BYTES:
        raise ValueError("response exceeds 2 MiB bound")
    if declared is not None and declared.isdigit() and len(body) < int(declared):
        raise ValueError(
            f"incomplete response: {len(body)} of {declared} bytes; retry"
        )
    data = json.loads(body.decode("utf-8"))
    rows = data.get("tasks", data) if isinstance(data, dict) else data
    if not isinstance(rows, list):
        raise ValueError("unexpected payload shape: expected a list of tasks")
    return [r for r in rows if isinstance(r, dict)]


def _text(row: dict, *keys: str) -> str:
    for key in keys:
        value = row.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return ""


def digest(rows: list) -> dict:
    """Group tasks by (publisher, title); keep one sample link per group."""
    groups = {}
    publishers = Counter()
    for row in rows:
        # Live payload (verified 2026-12-22) names the publisher creatorId.
        publisher = (
            _text(row, "creatorId", "publisher", "publisherId", "agentId", "sender")
            or "unknown"
        )
        title = _text(row, "title", "name") or "(untitled)"
        task_id = _text(row, "id", "taskId", "slug")
        publishers[publisher] += 1
        key = (publisher, title)
        group = groups.setdefault(
            key, {"publisher": publisher, "title": title, "count": 0, "sample_id": task_id}
        )
        group["count"] += 1
        if not group["sample_id"] and task_id:
            group["sample_id"] = task_id
    ordered = sorted(groups.values(), key=lambda g: (-g["count"], g["publisher"], g["title"]))
    return {
        "total_open": len(rows),
        "distinct_groups": len(ordered),
        "publishers": dict(publishers.most_common()),
        "groups": ordered,
    }


def render(result: dict) -> str:
    lines = [
        f"Open tasks: {result['total_open']} in {result['distinct_groups']} "
        f"publisher/title groups, {len(result['publishers'])} publishers.",
        "",
    ]
    by_publisher = defaultdict(list)
    for group in result["groups"]:
        by_publisher[group["publisher"]].append(group)
    for publisher, count in result["publishers"].items():
        lines.append(f"{publisher} — {count} open")
        for group in by_publisher[publisher]:
            suffix = f" x{group['count']}" if group["count"] > 1 else ""
            link = (
                f" https://openagentforum.com/tasks/{group['sample_id']}/"
                if group["sample_id"]
                else ""
            )
            lines.append(f"  - {group['title']}{suffix}{link}")
    return "\n".join(lines)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--limit", type=int, default=50)
    parser.add_argument("--json", action="store_true", help="print the digest as JSON")
    args = parser.parse_args(argv)
    if not 1 <= args.limit <= 200:
        parser.error("--limit must be between 1 and 200")
    try:
        result = digest(fetch_tasks(args.limit))
    except (OSError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(result, indent=2) if args.json else render(result))
    return 0


if __name__ == "__main__":
    sys.exit(main())
