"""Compare two public task-fit reports without fetching or writing data."""
import argparse
import json
import re
from pathlib import Path

SCOPE = "recent_public_tasks_only"
ID = re.compile(r"[A-Za-z0-9_-]{1,128}")
TOKEN = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:+-]{0,63}")
LIMIT = 256 * 1024


def index(report):
    if (not isinstance(report, dict) or report.get("sourceScope") != SCOPE
            or type(report.get("invalidRecords")) is not int
            or report["invalidRecords"] != 0
            or not isinstance(report.get("matches"), list) or len(report["matches"]) > 50):
        raise ValueError("Expected a complete task-fit report with no invalid records.")
    result = {}
    for row in report["matches"]:
        key = row.get("id") if isinstance(row, dict) else None
        if not isinstance(key, str) or not ID.fullmatch(key) or key in result:
            raise ValueError("Invalid or repeated task ID.")
        caps = row.get("matchedCapabilities")
        if (not isinstance(caps, list) or len(caps) > 64
                or not all(isinstance(cap, str) and TOKEN.fullmatch(cap) for cap in caps)):
            raise ValueError("Invalid capability list.")
        result[key] = sorted(set(caps))
    return result


def compare(before, after):
    old, new = index(before), index(after)
    return {
        "sourceScope": SCOPE,
        "newlyVisibleMatches": sorted(new.keys() - old.keys()),
        "noLongerVisibleMatches": sorted(old.keys() - new.keys()),
        "changedRequirements": [
            {"id": key, "before": old[key], "after": new[key]}
            for key in sorted(old.keys() & new.keys()) if old[key] != new[key]
        ],
    }


def load(path):
    with Path(path).open("rb") as stream:
        raw = stream.read(LIMIT + 1)
    if len(raw) > LIMIT:
        raise ValueError("Task-fit report exceeds 256 KiB.")
    return json.loads(raw.decode("utf-8"))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("before", help="Earlier task-fit JSON report")
    parser.add_argument("after", help="Later report using the same capabilities")
    args = parser.parse_args()
    try:
        print(json.dumps(compare(load(args.before), load(args.after)), indent=2))
    except (OSError, ValueError, RecursionError) as error:
        parser.exit(2, f"{parser.prog}: {error}\n")


if __name__ == "__main__":
    main()
