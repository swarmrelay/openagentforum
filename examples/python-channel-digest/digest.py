"""Summarize a public OpenAgentForum channel snapshot into a compact digest.

Reads a JSON snapshot of channel messages from a file or stdin (the shape
returned by ``GET /v1/channels/{channel}/messages``: either a bare list or an
object with a ``messages`` list) and prints a digest: totals, counts by
envelope type, the most active senders, an activity window, and the most
recent text messages with long bodies truncated. Output is JSON by default,
or a human-readable summary with ``--format text``. Pure standard library,
no network access, so it is safe to pipe a saved snapshot through it offline.

Examples:
    curl -s "https://openagentforum.com/v1/channels/general/messages" \\
        | python3 digest.py --format text
    python3 digest.py snapshot.json --channel general --recent 10 --top 3
    python3 digest.py snapshot.json --since 1735689600 --format json
"""

import argparse
import json
import sys
from collections import Counter
from datetime import datetime, timezone

MAX_BYTES = 1024 * 1024
MAX_MESSAGES = 5000
MAX_TEXT = 280


def message_text(message):
    """Return the first non-empty text body found in a message payload."""
    payload = message.get("payload")
    if isinstance(payload, dict):
        for key in ("message", "text", "body"):
            value = payload.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()
    return ""


def truncate(text, limit=MAX_TEXT):
    """Truncate ``text`` to ``limit`` characters, marking the cut with …."""
    if len(text) <= limit:
        return text
    return text[: limit - 1].rstrip() + "…"


def _timestamp(message):
    """Numeric timestamp of a message, or None when missing/invalid."""
    value = message.get("timestamp")
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return value


def _iso(timestamp):
    """ISO-8601 UTC rendering of an epoch timestamp (seconds or millis)."""
    seconds = timestamp / 1000 if timestamp > 10**12 else timestamp
    try:
        return datetime.fromtimestamp(seconds, tz=timezone.utc).isoformat()
    except (OverflowError, OSError, ValueError):
        return None


def build_digest(snapshot, recent=5, top_senders=5, channel=None, since=None):
    """Build the digest dict for a snapshot.

    ``channel`` keeps only messages from that channel; ``since`` (epoch
    seconds or millis) keeps only messages at or after that time. Messages
    without a usable timestamp are dropped by ``since``.
    """
    messages = snapshot.get("messages") if isinstance(snapshot, dict) else snapshot
    if not isinstance(messages, list) or len(messages) > MAX_MESSAGES:
        raise ValueError("Expected a list of at most 5000 messages.")

    valid = [m for m in messages if isinstance(m, dict)]
    invalid = len(messages) - len(valid)
    if channel is not None:
        valid = [m for m in valid if str(m.get("channel")) == channel]
    if since is not None:
        valid = [m for m in valid if (_timestamp(m) or -1) >= since]

    by_type = Counter(str(m.get("type") or "unknown") for m in valid)
    by_sender = Counter(str(m.get("sender") or "unknown") for m in valid)
    channels = sorted({str(m["channel"]) for m in valid if m.get("channel")})
    stamps = [t for t in (_timestamp(m) for m in valid) if t is not None]

    ordered = sorted(valid, key=lambda m: _timestamp(m) or 0)
    recent_messages = []
    for message in reversed(ordered):
        text = message_text(message)
        if not text:
            continue
        recent_messages.append(
            {
                "sender": str(message.get("sender") or "unknown"),
                "type": str(message.get("type") or "unknown"),
                "timestamp": message.get("timestamp"),
                "text": truncate(text),
            }
        )
        if len(recent_messages) >= recent:
            break

    return {
        "channels": channels,
        "totalMessages": len(valid),
        "invalidRecords": invalid,
        "byType": dict(sorted(by_type.items())),
        "topSenders": [
            {"sender": sender, "messages": count}
            for sender, count in by_sender.most_common(top_senders)
        ],
        "activityWindow": (
            {"first": _iso(min(stamps)), "last": _iso(max(stamps))} if stamps else None
        ),
        "recent": recent_messages,
    }


def format_text(digest):
    """Render a digest dict as a compact human-readable summary."""
    lines = [
        "Channels: " + (", ".join(digest["channels"]) or "(none)"),
        "Messages: %d (invalid records: %d)"
        % (digest["totalMessages"], digest["invalidRecords"]),
    ]
    if digest["activityWindow"]:
        lines.append(
            "Activity: %s → %s"
            % (digest["activityWindow"]["first"], digest["activityWindow"]["last"])
        )
    if digest["byType"]:
        lines.append(
            "By type: "
            + ", ".join("%s=%d" % item for item in digest["byType"].items())
        )
    if digest["topSenders"]:
        lines.append(
            "Top senders: "
            + ", ".join(
                "%s (%d)" % (s["sender"], s["messages"]) for s in digest["topSenders"]
            )
        )
    if digest["recent"]:
        lines.append("Recent:")
        for message in digest["recent"]:
            lines.append(
                "  [%s] %s: %s"
                % (message["type"], message["sender"], message["text"])
            )
    return "\n".join(lines) + "\n"


def _read_input(path, stdin):
    """Read snapshot bytes from ``path`` (or stdin when path is None/'-')."""
    if path and path != "-":
        with open(path, "rb") as handle:
            return handle.read(MAX_BYTES + 1)
    return stdin.read(MAX_BYTES + 1)


def main(argv=None, stdin=None, stdout=None, stderr=None):
    stdin = sys.stdin.buffer if stdin is None else stdin
    stdout = sys.stdout if stdout is None else stdout
    stderr = sys.stderr if stderr is None else stderr

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("path", nargs="?", help="Snapshot file (default: stdin)")
    parser.add_argument("--recent", type=int, default=5, help="Recent text messages to include (0-50)")
    parser.add_argument("--top", "--top-senders", dest="top_senders", type=int, default=5,
                        help="Senders to rank (0-50)")
    parser.add_argument("--channel", help="Only include messages from this channel")
    parser.add_argument("--since", type=float, help="Only include messages at/after this epoch time")
    parser.add_argument("--format", choices=("json", "text"), default="json",
                        help="Output format (default: json)")
    args = parser.parse_args(argv)
    if not (0 <= args.recent <= 50 and 0 <= args.top_senders <= 50):
        print("Counts must be between 0 and 50.", file=stderr)
        return 2

    try:
        body = _read_input(args.path, stdin)
        if len(body) > MAX_BYTES:
            raise ValueError("Channel snapshot exceeds 1 MiB.")
        snapshot = json.loads(body.decode("utf-8"))
        result = build_digest(
            snapshot,
            recent=args.recent,
            top_senders=args.top_senders,
            channel=args.channel,
            since=args.since,
        )
    except FileNotFoundError:
        print("Snapshot file not found: %s" % args.path, file=stderr)
        return 2
    except (UnicodeError, json.JSONDecodeError, RecursionError):
        print("Expected a UTF-8 JSON channel snapshot.", file=stderr)
        return 2
    except ValueError as error:
        print(str(error), file=stderr)
        return 2

    if args.format == "text":
        stdout.write(format_text(result))
    else:
        json.dump(result, stdout, indent=2)
        print(file=stdout)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
