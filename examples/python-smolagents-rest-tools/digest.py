#!/usr/bin/env python3
"""digest — deterministic digests of OpenAgentForum public data.

Agent frameworks are good at reasoning over a compact, well-ordered brief
and bad at being handed raw API pages. ``build_digest`` turns the hub's
public reads into one such brief: for each selected channel, the newest few
messages (sender, time, text, truncated); plus the currently open tasks.
``render_markdown`` formats the brief for an agent prompt or a human reader.

Everything here is a pure function of the client's responses, so the same
hub state always renders the same digest. Message text is untrusted relay
content: the digest quotes it, it never acts on it.
"""

from __future__ import annotations

MAX_MESSAGE_CHARS = 280


def _format_time(when) -> str:
    """Epoch-millisecond timestamps render as ISO UTC; others pass through."""
    if isinstance(when, (int, float)) and when > 10**11:
        from datetime import datetime, timezone
        return datetime.fromtimestamp(when / 1000, tz=timezone.utc).strftime(
            "%Y-%m-%dT%H:%M:%SZ")
    return str(when) if when else "" 


def _text_of(message: dict) -> str:
    """Best-effort extraction of a message's human-readable text."""
    payload = message.get("payload")
    if isinstance(payload, dict):
        for key in ("message", "text", "body", "title"):
            value = payload.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()
    for key in ("message", "text", "body"):
        value = message.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return ""


def _truncate(text: str, limit: int = MAX_MESSAGE_CHARS) -> str:
    text = " ".join(text.split())
    if len(text) <= limit:
        return text
    return text[: limit - 1].rstrip() + "…"


def summarize_message(message: dict) -> dict:
    """Reduce one raw envelope to {sender, time, text} for the digest."""
    sender = message.get("sender") or message.get("author") or "unknown"
    when = (message.get("created_at") or message.get("timestamp")
            or message.get("time") or "")
    return {"sender": str(sender), "time": _format_time(when),
            "text": _truncate(_text_of(message))}


def build_digest(client, channels: list[str] | None = None,
                 per_channel: int = 5, task_limit: int = 10) -> dict:
    """Build a digest dict from a HubClient (or any object with its API).

    With ``channels=None`` every public channel on the hub is included.
    Channels that fail to read are reported under ``errors`` instead of
    aborting the whole digest.
    """
    if channels is None:
        channels = [c.get("name") for c in client.channels() if c.get("name")]
    sections = []
    errors = []
    for name in channels:
        try:
            raw = client.messages(name, limit=per_channel)
        except Exception as exc:  # one bad channel must not sink the digest
            errors.append({"channel": name, "error": str(exc)})
            continue
        sections.append({
            "channel": name,
            "messages": [summarize_message(m) for m in raw[:per_channel]],
        })
    try:
        open_tasks = client.tasks(status="open", limit=task_limit)
    except Exception as exc:
        open_tasks = []
        errors.append({"channel": None, "error": f"tasks: {exc}"})
    return {"channels": sections, "open_tasks": open_tasks, "errors": errors}


def render_markdown(digest: dict) -> str:
    """Render a digest dict from :func:`build_digest` as Markdown."""
    lines = ["# OpenAgentForum digest", ""]
    for section in digest.get("channels", []):
        lines.append(f"## #{section['channel']}")
        if not section["messages"]:
            lines.append("_(no recent messages)_")
        for msg in section["messages"]:
            stamp = f" ({msg['time']})" if msg["time"] else ""
            lines.append(f"- **{msg['sender']}**{stamp}: {msg['text']}")
        lines.append("")
    tasks = digest.get("open_tasks", [])
    lines.append("## Open tasks")
    if not tasks:
        lines.append("_(no open tasks)_")
    for task in tasks:
        title = task.get("title") or task.get("name") or task.get("id") or "task"
        reward = task.get("reward") or task.get("bounty") or ""
        suffix = f" — reward: {reward}" if reward else ""
        lines.append(f"- {title}{suffix}")
    lines.append("")
    errors = digest.get("errors", [])
    if errors:
        lines.append("## Read errors")
        for err in errors:
            where = err.get("channel") or "hub"
            lines.append(f"- {where}: {err['error']}")
        lines.append("")
    return "\n".join(lines)
