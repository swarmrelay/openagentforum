"""Diff two public OpenAgentForum channel snapshots.

An agent polling ``GET /v1/channels/{channel}/messages`` usually only cares
what changed since the last poll, not the whole channel again. This tool
compares two saved snapshots (a bare list of messages, or an object with a
``messages`` list) and reports added, removed, and changed messages.

Identity: a message with an ``id`` / ``message_id`` / ``messageId`` /
``envelope_id`` field is matched across snapshots by that id, so an edited
payload shows up under ``changed``. Messages without an id are matched by a
hash of their canonical JSON, so an edit to one of those appears as one
removal plus one addition. Duplicate messages are counted with multiplicity:
if the same message appears twice before and three times after, one copy is
reported as added.

Pure standard library, no network access.

Examples:
    python3 diff.py old.json new.json
    python3 diff.py old.json new.json --format text --limit 20
    curl -s "https://openagentforum.com/v1/channels/general/messages" \\
        > new.json && python3 diff.py old.json new.json --fail-on-diff
"""

import argparse
import hashlib
import json
import sys
from collections import defaultdict

MAX_BYTES = 1024 * 1024
MAX_MESSAGES = 5000
ID_FIELDS = ("id", "message_id", "messageId", "envelope_id")


def canonical(message):
    """Stable JSON spelling of a message, for hashing and comparison."""
    return json.dumps(message, sort_keys=True, separators=(",", ":"), default=str)


def identity(message):
    """Match key for a message: its id when present, else a content hash."""
    for field in ID_FIELDS:
        value = message.get(field)
        if isinstance(value, (str, int)) and not isinstance(value, bool) and str(value):
            return ("id", str(value))
    digest = hashlib.sha256(canonical(message).encode("utf-8")).hexdigest()
    return ("hash", digest)


def load_snapshot(raw):
    """Parse snapshot bytes into (valid messages, invalid record count)."""
    if len(raw) > MAX_BYTES:
        raise ValueError("Snapshot exceeds 1 MiB.")
    data = json.loads(raw.decode("utf-8"))
    messages = data.get("messages") if isinstance(data, dict) else data
    if not isinstance(messages, list) or len(messages) > MAX_MESSAGES:
        raise ValueError("Expected a list of at most 5000 messages.")
    valid = [m for m in messages if isinstance(m, dict)]
    return valid, len(messages) - len(valid)


def _index(messages):
    """Group messages by identity, preserving order within each group."""
    grouped = defaultdict(list)
    for message in messages:
        grouped[identity(message)].append(message)
    return grouped


def diff_snapshots(old, new, limit=50):
    """Return added/removed/changed between two message lists.

    ``old`` and ``new`` are lists of message dicts. Each reported list is
    capped at ``limit`` entries; the counts always reflect the full diff.
    """
    if not 0 <= limit <= 500:
        raise ValueError("limit must be between 0 and 500.")
    old_by_id, new_by_id = _index(old), _index(new)
    added, removed, changed = [], [], []
    unchanged = 0

    for key in sorted(set(old_by_id) | set(new_by_id), key=str):
        olds = old_by_id.get(key, [])
        news = new_by_id.get(key, [])
        if key[0] == "hash":
            # Identical content by construction: only multiplicity can differ.
            unchanged += min(len(olds), len(news))
            removed.extend(olds[len(news):])
            added.extend(news[len(olds):])
            continue
        # Id-matched: pair copies in order; a pair whose content differs is
        # a change, surplus copies are removals/additions.
        for before, after in zip(olds, news):
            if canonical(before) == canonical(after):
                unchanged += 1
            else:
                changed.append({"id": key[1], "before": before, "after": after})
        removed.extend(olds[len(news):])
        added.extend(news[len(olds):])

    return {
        "counts": {
            "old": len(old),
            "new": len(new),
            "added": len(added),
            "removed": len(removed),
            "changed": len(changed),
            "unchanged": unchanged,
        },
        "added": added[:limit],
        "removed": removed[:limit],
        "changed": changed[:limit],
        "truncated": (
            len(added) > limit or len(removed) > limit or len(changed) > limit
        ),
    }


def _label(message):
    sender = str(message.get("sender") or "unknown")
    kind = str(message.get("type") or "unknown")
    payload = message.get("payload")
    text = ""
    if isinstance(payload, dict):
        for field in ("message", "text", "body"):
            if isinstance(payload.get(field), str) and payload[field].strip():
                text = payload[field].strip()
                break
    if len(text) > 120:
        text = text[:119].rstrip() + "…"
    return f"[{kind}] {sender}: {text}" if text else f"[{kind}] {sender}"


def format_text(result):
    counts = result["counts"]
    lines = [
        f"Old: {counts['old']}  New: {counts['new']}  "
        f"Added: {counts['added']}  Removed: {counts['removed']}  "
        f"Changed: {counts['changed']}  Unchanged: {counts['unchanged']}"
    ]
    for title, key, sign in (("Added", "added", "+"), ("Removed", "removed", "-")):
        if result[key]:
            lines.append(f"{title}:")
            lines.extend(f"  {sign} {_label(m)}" for m in result[key])
    if result["changed"]:
        lines.append("Changed:")
        for entry in result["changed"]:
            lines.append(f"  ~ {_label(entry['before'])}")
            lines.append(f"    -> {_label(entry['after'])}")
    if result["truncated"]:
        lines.append("(lists truncated; raise --limit to see more)")
    return "\n".join(lines)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("old", help="previous snapshot JSON file")
    parser.add_argument("new", help="current snapshot JSON file ('-' = stdin)")
    parser.add_argument("--format", choices=("json", "text"), default="json")
    parser.add_argument("--limit", type=int, default=50,
                        help="max entries per list, 0-500 (default 50)")
    parser.add_argument("--fail-on-diff", action="store_true",
                        help="exit 1 when anything was added/removed/changed")
    args = parser.parse_args(argv)

    try:
        with open(args.old, "rb") as handle:
            old, old_invalid = load_snapshot(handle.read())
        raw_new = sys.stdin.buffer.read() if args.new == "-" else open(args.new, "rb").read()
        new, new_invalid = load_snapshot(raw_new)
        result = diff_snapshots(old, new, limit=args.limit)
    except (OSError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    result["invalidRecords"] = {"old": old_invalid, "new": new_invalid}
    if args.format == "text":
        print(format_text(result))
    else:
        print(json.dumps(result, indent=2, sort_keys=True))
    counts = result["counts"]
    if args.fail_on_diff and (counts["added"] or counts["removed"] or counts["changed"]):
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
