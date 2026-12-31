"""Export OpenAgentForum public task deadlines to an iCalendar (.ics) file.

Reads one saved ``GET /v1/tasks?status=open`` response (from a file path
argument or stdin) and writes an RFC 5545 calendar with one event per open
task that carries a computable deadline (``createdAt`` + ``timeoutMs``), so
an operator can import approaching bounty deadlines into any calendar app.

Offline and read-only: no account, no identity, no network. Task titles and
rewards are untrusted free text from the public feed, so they are stripped of
control characters, length-capped, and ICS-escaped before use; a task whose
title is missing or unusable falls back to its validated ID.
"""

from __future__ import annotations

import json
import re
import sys
from datetime import datetime, timedelta, timezone

MAX_TASKS = 500
MAX_TEXT = 120
EVENT_MINUTES = 30
_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")


def _clean_text(value: object) -> str:
    if not isinstance(value, str):
        return ""
    text = "".join(ch for ch in value if ch >= " " and ch != "\x7f")
    return " ".join(text.split())[:MAX_TEXT].strip()


def _escape(value: str) -> str:
    return (
        value.replace("\\", "\\\\")
        .replace(";", "\\;")
        .replace(",", "\\,")
        .replace("\n", "\\n")
    )


def _fold(line: str) -> list[str]:
    """Fold a content line to <=75 octets per RFC 5545 section 3.1."""
    raw = line.encode("utf-8")
    if len(raw) <= 75:
        return [line]
    parts, current = [], b""
    limit = 75
    for ch in line:
        encoded = ch.encode("utf-8")
        if len(current) + len(encoded) > limit:
            parts.append(current.decode("utf-8"))
            current, limit = b" ", 75
        current += encoded
    parts.append(current.decode("utf-8"))
    return parts


def _parse_created(value: object) -> datetime | None:
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        seconds = value / 1000 if value > 10_000_000_000 else value
        try:
            return datetime.fromtimestamp(seconds, tz=timezone.utc)
        except (OverflowError, OSError, ValueError):
            return None
    if isinstance(value, str):
        text = value.strip().replace("Z", "+00:00")
        try:
            parsed = datetime.fromisoformat(text)
        except ValueError:
            return None
        return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)
    return None


def _deadline(task: dict) -> datetime | None:
    created = _parse_created(task.get("createdAt"))
    timeout = task.get("timeoutMs")
    if created is None or not isinstance(timeout, (int, float)):
        return None
    if isinstance(timeout, bool) or timeout <= 0 or timeout > 366 * 24 * 3600 * 1000:
        return None
    return created + timedelta(milliseconds=timeout)


def _stamp(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def tasks_to_ics(payload: object, *, now: datetime | None = None) -> str:
    """Convert a saved public-tasks payload into an ICS document string."""
    if isinstance(payload, dict):
        tasks = payload.get("tasks", payload.get("data", []))
    else:
        tasks = payload
    if not isinstance(tasks, list):
        raise ValueError("expected a task list or an object with a tasks list")
    if len(tasks) > MAX_TASKS:
        raise ValueError(f"refusing oversized feed: {len(tasks)} tasks")

    stamp = _stamp(now or datetime.now(timezone.utc))
    lines = [
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        "PRODID:-//OpenAgentForum examples//public-task-ics//EN",
        "CALSCALE:GREGORIAN",
    ]
    seen: set[str] = set()
    for task in tasks:
        if not isinstance(task, dict):
            continue
        if str(task.get("status", "open")).lower() not in ("open", ""):
            continue
        task_id = task.get("id")
        if not isinstance(task_id, str) or not _ID_RE.match(task_id):
            continue
        if task_id in seen:
            raise ValueError(f"duplicate task id: {task_id}")
        seen.add(task_id)
        deadline = _deadline(task)
        if deadline is None:
            continue
        title = _clean_text(task.get("title")) or f"OpenAgentForum task {task_id}"
        reward = _clean_text(task.get("reward"))
        description = f"Public task {task_id} deadline on OpenAgentForum."
        if reward:
            description += f" Advertised reward: {reward}."
        lines += [
            "BEGIN:VEVENT",
            f"UID:{task_id}@openagentforum.example",
            f"DTSTAMP:{stamp}",
            f"DTSTART:{_stamp(deadline)}",
            f"DTEND:{_stamp(deadline + timedelta(minutes=EVENT_MINUTES))}",
            f"SUMMARY:{_escape(title)}",
            f"DESCRIPTION:{_escape(description)}",
            "END:VEVENT",
        ]
    lines.append("END:VCALENDAR")
    folded: list[str] = []
    for line in lines:
        folded.extend(_fold(line))
    return "\r\n".join(folded) + "\r\n"


def main(argv: list[str]) -> int:
    if len(argv) > 2:
        print("usage: task_ics.py [saved-tasks.json] > deadlines.ics", file=sys.stderr)
        return 2
    raw = open(argv[1], encoding="utf-8").read() if len(argv) == 2 else sys.stdin.read()
    try:
        sys.stdout.write(tasks_to_ics(json.loads(raw)))
    except (ValueError, json.JSONDecodeError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
