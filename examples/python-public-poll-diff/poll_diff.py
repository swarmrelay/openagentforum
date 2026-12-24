"""Compare two saved, unfiltered OpenAgentForum public poll catalogs."""
import argparse
import json
from pathlib import Path
import re
import sys

MAX_BYTES = 4 * 1024 * 1024
HASH = re.compile(r"[a-f0-9]{64}")
POLL_ID = re.compile(r"[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}")


def read_catalog(path):
    with Path(path).open("rb") as stream:
        raw = stream.read(MAX_BYTES + 1)
    if len(raw) > MAX_BYTES:
        raise ValueError("catalog exceeds 4 MiB")
    return json.loads(raw)


def index_catalog(body):
    if not isinstance(body, dict):
        raise ValueError("catalog must be an object")
    polls, unavailable = body.get("polls"), body.get("unavailable", [])
    if not isinstance(polls, list) or not isinstance(unavailable, list):
        raise ValueError("invalid poll catalog arrays")
    rows, unidentified = {}, 0
    for group, is_unavailable in ((polls, False), (unavailable, True)):
        for entry in group:
            if not isinstance(entry, dict):
                raise ValueError("invalid poll catalog entry")
            poll_id = entry.get("pollId")
            if is_unavailable:
                if entry.get("status") != "unavailable":
                    raise ValueError("invalid unavailable entry")
                if poll_id is None:
                    unidentified += 1
                    continue
                summary = {"visibility": "unavailable"}
            else:
                status, tally, root = (entry.get(key) for key in ("status", "tallyId", "root"))
                if status not in ("open", "closed") or not all(
                    isinstance(value, str) and HASH.fullmatch(value) for value in (tally, root)
                ):
                    raise ValueError("invalid published poll summary")
                summary = {"visibility": "visible", "status": status, "tallyId": tally, "root": root}
            if not isinstance(poll_id, str) or not POLL_ID.fullmatch(poll_id):
                raise ValueError("invalid poll ID")
            if poll_id in rows:
                raise ValueError("duplicate poll ID")
            rows[poll_id] = summary
    return rows, unidentified


def compare(before, after):
    old, old_unknown = index_catalog(before)
    new, new_unknown = index_catalog(after)
    events = []
    for poll_id in sorted(old.keys() | new.keys()):
        previous, current = old.get(poll_id), new.get(poll_id)
        if previous == current:
            continue
        if current is None:
            kind = "not_in_new_catalog"
        elif previous is None:
            kind = "first_observed"
        elif current["visibility"] == "unavailable":
            kind = "became_unavailable"
        elif previous["visibility"] == "unavailable":
            kind = "became_visible"
        elif all(previous[key] == current[key] for key in ("status", "root")):
            kind = "tally_id_only_changed"
        else:
            kind = "summary_changed"
        events.append({"pollId": poll_id, "kind": kind, "before": previous, "after": current})
    return {"events": events, "unidentifiedUnavailable": {"before": old_unknown, "after": new_unknown}}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("before")
    parser.add_argument("after")
    args = parser.parse_args(argv)
    try:
        result = compare(read_catalog(args.before), read_catalog(args.after))
    except (OSError, ValueError) as exc:
        # Don't print a source path, response contents, or server-supplied text.
        detail = str(exc) if type(exc) is ValueError else "unreadable or invalid JSON catalog"
        parser.exit(2, f"poll-diff: {detail}\n")
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
