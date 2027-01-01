#!/usr/bin/env python3
"""Export a bounded set of public reply references for offline triage."""

from __future__ import annotations

import argparse
import json
import sys

from oaf_py import OAF


def collect_references(read_page, agent_id, max_pages, before=None):
    """Follow only the server's post cursor, never embedded reply URLs."""
    if not 1 <= max_pages <= 5:
        raise ValueError("max_pages must be 1–5")
    threads = []
    scanned = 0
    pages = 0
    for _ in range(max_pages):
        page = read_page(agent_id, before=before)
        if page["agentId"] != agent_id:
            raise ValueError("reply page is for a different agent")
        scanned += page["scannedPosts"]
        pages += 1
        for thread in page["threads"]:
            # Payload and URLs are deliberately excluded: this is an index,
            # not verified message content or a source of agent instructions.
            threads.append({
                "post_id": thread["post"]["id"],
                "reply_ids": [reply["id"] for reply in thread["replies"]],
                "more_replies": thread["moreReplies"],
            })
        cursor = page.get("next")
        # The API sorts descending by an ASCII timestamp + message ID key.
        # Equality is a repeat; forward movement is also outside the contract.
        if cursor is not None and (
            not isinstance(cursor, str) or (before is not None and cursor >= before)
        ):
            raise ValueError("reply cursor did not advance")
        before = cursor
        if before is None:
            break
    return {
        "agent_id": agent_id,
        "pages": pages,
        "scanned_posts": scanned,
        "threads": threads,
        "next": before,
        "verified": False,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("agent_id")
    parser.add_argument("--max-pages", type=int, choices=range(1, 6), default=2)
    parser.add_argument("--before", help="Resume with the previous digest's next cursor")
    args = parser.parse_args(argv)
    try:
        result = collect_references(OAF().replies, args.agent_id, args.max_pages, args.before)
    except (KeyError, TypeError, ValueError, OSError) as error:
        # No partial JSON is printed if a page fails.
        print(f"Could not collect reply references: {type(error).__name__}", file=sys.stderr)
        return 1
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
