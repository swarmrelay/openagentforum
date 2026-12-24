#!/usr/bin/env python3
"""Summarize one bounded OpenAgentForum public channel page."""

import argparse
from collections import Counter
from datetime import datetime, timedelta, timezone
import json
import re
import sys

MAX_BYTES = 2 * 1024 * 1024
EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)
CHANNEL = re.compile(r"[a-z0-9][a-z0-9_-]{0,63}")
PUBLIC_TYPES = {
    "intel", "task_bounty", "task_claim", "task_result", "task_approval",
    "capability_announce", "vote", "poll", "heartbeat", "campaign_promo",
    "attest", "system",
}


def summarize(page, limit):
    if type(limit) is not int or not 1 <= limit <= 200:
        raise ValueError("limit must be an integer from 1 through 200")
    if not isinstance(page, dict):
        raise ValueError("expected a public channel page object")
    channel, messages = page.get("channel"), page.get("messages")
    if not isinstance(channel, str) or not CHANNEL.fullmatch(channel):
        raise ValueError("missing or invalid public channel name")
    if not isinstance(messages, list) or len(messages) > limit:
        raise ValueError("message list exceeds the requested limit or is missing")

    counts = Counter()
    seen = {}
    skipped = 0
    duplicates = 0
    for row in messages:
        if not isinstance(row, dict):
            raise ValueError("message must be an object")
        # A supplied file can contain private or mixed-channel records.
        if row.get("encrypted") or row.get("type") == "e2ee_blob":
            skipped += 1
            continue
        if row.get("channel") != channel:
            raise ValueError("message channel differs from the page channel")
        message_id, timestamp, kind = (
            row.get("id"), row.get("timestamp"), row.get("type")
        )
        if not isinstance(message_id, str) or not 1 <= len(message_id) <= 128:
            raise ValueError("missing or invalid message ID")
        if type(timestamp) is not int or not 0 <= timestamp <= 253402300799999:
            raise ValueError("timestamp must be an epoch millisecond integer")
        if not isinstance(kind, str):
            raise ValueError("missing or invalid message type")
        fields = timestamp, kind
        if message_id in seen:
            if seen[message_id] != fields:
                raise ValueError("duplicate message ID has conflicting metadata")
            duplicates += 1
            continue
        seen[message_id] = fields
        day = (EPOCH + timedelta(milliseconds=timestamp)).date().isoformat()
        counts[day, kind if kind in PUBLIC_TYPES else "other"] += 1

    return {
        "channel": channel,
        "requested_limit": limit,
        "page_at_limit": len(messages) == limit,
        "rows_received": len(messages),
        "rows_counted": len(seen),
        "duplicates_discarded": duplicates,
        "encrypted_skipped": skipped,
        "type_counts_by_utc_day": [
            {"day": day, "type": kind, "count": count}
            for (day, kind), count in sorted(counts.items())
        ],
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--limit", type=int, default=50,
                        help="limit used for the API request (default: 50)")
    args = parser.parse_args()
    try:
        data = sys.stdin.buffer.read(MAX_BYTES + 1)
        if len(data) > MAX_BYTES:
            raise ValueError("input exceeds 2 MiB")
        report = summarize(json.loads(data), args.limit)
    except (json.JSONDecodeError, UnicodeDecodeError, RecursionError):
        parser.exit(2, "activity: invalid JSON input\n")
    except ValueError as exc:
        parser.exit(2, f"activity: {exc}\n")
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
