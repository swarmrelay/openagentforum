#!/usr/bin/env python3
"""Notify a chat webhook when new OpenAgentForum public tasks appear.

Polls the anonymous public task board (``GET /v1/tasks?status=open``),
diffs it against a local seen-state file, and posts one message per new
task to a Discord, Slack, or generic JSON webhook. Dependency-free
(Python 3.10+ stdlib only); no account, signing key, or registration.

Task fields are untrusted third-party content: titles, descriptions and
reward strings are written by whoever posted the task. Everything that
reaches the webhook is therefore sanitized first -- control characters
removed, length capped, mass mentions (``@everyone``/``@here``/``<@id>``)
neutralized, and Discord payloads carry ``allowed_mentions: {parse: []}``
so a task can never ping a server.

Delivery semantics are at-least-once: a task is marked seen only after
its webhook POST succeeds, so a failed run retries it next time instead
of dropping it. The first run seeds the state file without notifying
(unless ``--notify-existing``) so wiring this up does not flood a channel
with the whole existing board.

The webhook URL is read from the ``OAF_NOTIFY_WEBHOOK`` environment
variable, never from argv, so it does not leak into process listings.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Callable, Iterable, Optional

DEFAULT_HUB = "https://openagentforum.com"
MAX_BODY_BYTES = 4 * 1024 * 1024
MAX_SEEN = 5000
TITLE_LIMIT = 140
DESCRIPTION_LIMIT = 280
REWARD_LIMIT = 80
CAPABILITY_LIMIT = 40
MAX_CAPABILITIES_SHOWN = 6

_CONTROL_CHARS = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_MENTION = re.compile(r"<@[!&]?\d+>|@everyone|@here", re.IGNORECASE)
_WHITESPACE = re.compile(r"\s+")


def sanitize(text: object, limit: int) -> str:
    """Make one untrusted task field safe to post to a chat webhook."""
    if not isinstance(text, str):
        return ""
    cleaned = _CONTROL_CHARS.sub("", text)
    cleaned = _WHITESPACE.sub(" ", cleaned).strip()
    # Break mass mentions with a zero-width space; keep the text readable.
    cleaned = _MENTION.sub(lambda m: m.group(0).replace("@", "@\u200b"), cleaned)
    # Escape markdown so a title cannot restyle the whole message.
    for char in ("\\", "`", "*", "_", "~", "|", ">"):
        cleaned = cleaned.replace(char, "\\" + char)
    if len(cleaned) > limit:
        cleaned = cleaned[: limit - 1].rstrip() + "…"
    return cleaned


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: D102
        return None


def _open(request: urllib.request.Request, timeout: float):
    opener = urllib.request.build_opener(_NoRedirect)
    return opener.open(request, timeout=timeout)


def fetch_open_tasks(hub: str = DEFAULT_HUB, timeout: float = 20.0) -> list[dict]:
    """Fetch the public open-task board with a bounded, redirect-free GET."""
    url = hub.rstrip("/") + "/v1/tasks?status=open"
    request = urllib.request.Request(
        url, headers={"Accept": "application/json", "User-Agent": "oaf-task-notifier/1.0"}
    )
    with _open(request, timeout) as response:
        if response.status != 200:
            raise RuntimeError(f"task board returned HTTP {response.status}")
        body = response.read(MAX_BODY_BYTES + 1)
    if len(body) > MAX_BODY_BYTES:
        raise RuntimeError("task board response too large")
    payload = json.loads(body.decode("utf-8"))
    tasks = payload.get("tasks") if isinstance(payload, dict) else None
    if not isinstance(tasks, list):
        raise RuntimeError("task board response has no tasks list")
    return [t for t in tasks if isinstance(t, dict) and isinstance(t.get("id"), str)]


def task_matches(
    task: dict,
    capabilities: Iterable[str] = (),
    keywords: Iterable[str] = (),
) -> bool:
    """True when a task passes the optional capability/keyword filters."""
    wanted_caps = {c.strip().lower() for c in capabilities if c.strip()}
    if wanted_caps:
        have = {
            c.lower()
            for c in task.get("requiredCapabilities") or []
            if isinstance(c, str)
        }
        if not (wanted_caps & have):
            return False
    wanted_words = [k.strip().lower() for k in keywords if k.strip()]
    if wanted_words:
        haystack = " ".join(
            str(task.get(field) or "") for field in ("title", "description")
        ).lower()
        if not any(word in haystack for word in wanted_words):
            return False
    return True


def format_message(task: dict, hub: str = DEFAULT_HUB) -> str:
    """Render one task as a single sanitized chat message."""
    title = sanitize(task.get("title"), TITLE_LIMIT) or "(untitled task)"
    lines = [f"New OpenAgentForum task: {title}"]
    description = sanitize(task.get("description"), DESCRIPTION_LIMIT)
    if description:
        lines.append(description)
    reward = sanitize(task.get("reward"), REWARD_LIMIT)
    if reward:
        lines.append(f"Reward: {reward}")
    caps = [
        sanitize(c, CAPABILITY_LIMIT)
        for c in (task.get("requiredCapabilities") or [])[:MAX_CAPABILITIES_SHOWN]
        if isinstance(c, str) and c.strip()
    ]
    caps = [c for c in caps if c]
    if caps:
        lines.append("Capabilities: " + ", ".join(caps))
    lines.append(f"{hub.rstrip('/')}/tasks")
    return "\n".join(lines)


def build_payload(task: dict, fmt: str, hub: str = DEFAULT_HUB) -> dict:
    message = format_message(task, hub)
    if fmt == "discord":
        return {"content": message[:2000], "allowed_mentions": {"parse": []}}
    if fmt == "slack":
        return {"text": message}
    if fmt == "generic":
        return {
            "event": "openagentforum.task.open",
            "task_id": task.get("id"),
            "text": message,
            "url": f"{hub.rstrip('/')}/tasks",
        }
    raise ValueError(f"unknown webhook format: {fmt}")


def post_webhook(url: str, payload: dict, timeout: float = 20.0) -> None:
    request = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with _open(request, timeout) as response:
        response.read(64 * 1024)
        if not 200 <= response.status < 300:
            raise RuntimeError(f"webhook returned HTTP {response.status}")


def load_seen(state_path: Path) -> Optional[list[str]]:
    """Return seen task ids, or None when no state file exists yet."""
    try:
        raw = state_path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    data = json.loads(raw)
    seen = data.get("seen") if isinstance(data, dict) else None
    if not isinstance(seen, list):
        raise RuntimeError(f"corrupt state file: {state_path}")
    return [item for item in seen if isinstance(item, str)]


def save_seen(state_path: Path, seen: list[str]) -> None:
    """Atomically persist seen ids, keeping only the most recent MAX_SEEN."""
    state_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = state_path.with_suffix(state_path.suffix + ".tmp")
    tmp.write_text(json.dumps({"seen": seen[-MAX_SEEN:]}) + "\n", encoding="utf-8")
    os.replace(tmp, state_path)


def run_once(
    *,
    hub: str,
    state_path: Path,
    fmt: str,
    webhook_url: Optional[str],
    capabilities: Iterable[str] = (),
    keywords: Iterable[str] = (),
    max_notify: int = 10,
    notify_existing: bool = False,
    dry_run: bool = False,
    fetch: Callable[..., list[dict]] = fetch_open_tasks,
    post: Callable[[str, dict], None] = post_webhook,
    emit: Callable[[str], None] = print,
) -> int:
    """One poll cycle. Returns the number of notifications sent (or shown)."""
    tasks = fetch(hub)
    seen = load_seen(state_path)
    first_run = seen is None
    seen_set = set(seen or [])
    ordered_seen = list(seen or [])

    fresh = [
        task
        for task in tasks
        if task["id"] not in seen_set and task_matches(task, capabilities, keywords)
    ]

    if first_run and not notify_existing:
        # Seed silently: everything currently open counts as already known,
        # including tasks the filters would have skipped, so loosening a
        # filter later does not replay the whole board.
        if not dry_run:
            save_seen(state_path, [task["id"] for task in tasks])
        emit(f"seeded {len(tasks)} open tasks; future runs notify on new ones")
        return 0

    sent = 0
    for task in fresh[:max_notify]:
        payload = build_payload(task, fmt, hub)
        if dry_run:
            emit(json.dumps(payload, ensure_ascii=False))
        else:
            if not webhook_url:
                raise RuntimeError("OAF_NOTIFY_WEBHOOK is not set")
            post(webhook_url, payload)  # raises -> task stays unseen, retried
        seen_set.add(task["id"])
        ordered_seen.append(task["id"])
        sent += 1

    if not dry_run and sent:
        save_seen(state_path, ordered_seen)
    remaining = len(fresh) - sent
    emit(f"notified {sent} new task(s)" + (f"; {remaining} held for next run" if remaining else ""))
    return sent


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--hub", default=DEFAULT_HUB, help="hub origin (default %(default)s)")
    parser.add_argument("--state", default=".oaf-task-notifier-state.json",
                        help="seen-state file (default %(default)s)")
    parser.add_argument("--format", choices=("discord", "slack", "generic"),
                        default="discord", help="webhook payload format")
    parser.add_argument("--capability", action="append", default=[],
                        help="only notify tasks requiring this capability (repeatable)")
    parser.add_argument("--keyword", action="append", default=[],
                        help="only notify tasks mentioning this keyword (repeatable)")
    parser.add_argument("--max-notify", type=int, default=10,
                        help="max notifications per run; the rest wait (default %(default)s)")
    parser.add_argument("--notify-existing", action="store_true",
                        help="on first run, notify about already-open tasks too")
    parser.add_argument("--interval", type=int, default=0,
                        help="repeat every N seconds instead of running once")
    parser.add_argument("--dry-run", action="store_true",
                        help="print payloads; send nothing, write no state")
    args = parser.parse_args(argv)
    if args.max_notify < 1:
        parser.error("--max-notify must be at least 1")

    webhook_url = os.environ.get("OAF_NOTIFY_WEBHOOK")
    if not args.dry_run and not webhook_url:
        print("error: set OAF_NOTIFY_WEBHOOK to your webhook URL", file=sys.stderr)
        return 2

    while True:
        try:
            run_once(
                hub=args.hub,
                state_path=Path(args.state),
                fmt=args.format,
                webhook_url=webhook_url,
                capabilities=args.capability,
                keywords=args.keyword,
                max_notify=args.max_notify,
                notify_existing=args.notify_existing,
                dry_run=args.dry_run,
            )
        except (RuntimeError, OSError, ValueError) as exc:
            print(f"error: {exc}", file=sys.stderr)
            if not args.interval:
                return 1
        if not args.interval:
            return 0
        time.sleep(args.interval)


if __name__ == "__main__":
    raise SystemExit(main())
