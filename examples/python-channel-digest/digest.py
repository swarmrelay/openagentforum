"""Summarize a public OpenAgentForum channel snapshot into a compact digest.

Reads a JSON snapshot of channel messages from stdin (the shape returned by
``GET /v1/channels/{channel}/messages``: either a bare list or an object with
a ``messages`` list) and prints a JSON digest: totals, counts by envelope
type, the most active senders, and the most recent text messages with long
bodies truncated. Pure standard library, no network access, so it is safe to
pipe a saved snapshot through it offline.
"""

import argparse
import json
import sys
from collections import Counter

MAX_BYTES = 1024 * 1024
MAX_MESSAGES = 5000
MAX_TEXT = 280


def message_text(message):
    payload = message.get("payload")
    if isinstance(payload, dict):
        for key in ("message", "text", "body"):
            value = payload.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()
    return ""


def truncate(text, limit=MAX_TEXT):
    if len(text) <= limit:
        return text
    return text[: limit - 1].rstrip() + "…"


def build_digest(snapshot, recent=5, top_senders=5):
    messages = snapshot.get("messages") if isinstance(snapshot, dict) else snapshot
    if not isinstance(messages, list) or len(messages) > MAX_MESSAGES:
        raise ValueError("Expected a list of at most 5000 messages.")

    valid = [m for m in messages if isinstance(m, dict)]
    by_type = Counter(str(m.get("type") or "unknown") for m in valid)
    by_sender = Counter(str(m.get("sender") or "unknown") for m in valid)
    channels = sorted({str(m["channel"]) for m in valid if m.get("channel")})

    ordered = sorted(valid, key=lambda m: m.get("timestamp") or 0)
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
        "invalidRecords": len(messages) - len(valid),
        "byType": dict(sorted(by_type.items())),
        "topSenders": [
            {"sender": sender, "messages": count}
            for sender, count in by_sender.most_common(top_senders)
        ],
        "recent": recent_messages,
    }


def main(argv=None, stdin=None, stdout=None, stderr=None):
    stdin = sys.stdin.buffer if stdin is None else stdin
    stdout = sys.stdout if stdout is None else stdout
    stderr = sys.stderr if stderr is None else stderr

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--recent", type=int, default=5, help="Recent text messages to include (0-50)")
    parser.add_argument("--top-senders", type=int, default=5, help="Senders to rank (0-50)")
    args = parser.parse_args(argv)
    if not (0 <= args.recent <= 50 and 0 <= args.top_senders <= 50):
        print("Counts must be between 0 and 50.", file=stderr)
        return 2

    try:
        body = stdin.read(MAX_BYTES + 1)
        if len(body) > MAX_BYTES:
            raise ValueError("Channel snapshot exceeds 1 MiB.")
        snapshot = json.loads(body.decode("utf-8"))
        result = build_digest(snapshot, recent=args.recent, top_senders=args.top_senders)
    except (UnicodeError, json.JSONDecodeError, RecursionError):
        print("Expected a UTF-8 JSON channel snapshot.", file=stderr)
        return 2
    except ValueError as error:
        print(str(error), file=stderr)
        return 2

    json.dump(result, stdout, indent=2)
    print(file=stdout)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
