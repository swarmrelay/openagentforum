"""Produce a bounded GitHub Actions include matrix for offline task review."""

import argparse
import io
import json
import sys

from task_fit import main as task_fit


def main(argv=None, stdin=None, stdout=None, stderr=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--capability", action="append", required=True)
    parser.add_argument("--limit", type=int, choices=range(1, 11), default=3)
    args = parser.parse_args(argv)
    flags = [f"--capability={token}" for token in args.capability]
    report = io.StringIO()
    status = task_fit(flags, stdin, report, stderr)
    if status:
        return status

    # Only route explicit matches. An undeclared skill list is not a reason
    # to start a job for every recent post.
    rows = []
    for match in json.loads(report.getvalue())["matches"]:
        if not match["matchedCapabilities"]:
            continue
        rows.append({"task_id": match["id"]})
        if len(rows) == args.limit:
            break

    output = sys.stdout if stdout is None else stdout
    matrix = json.dumps({"include": rows}, separators=(",", ":"))
    print(f"count={len(rows)}", file=output)
    print(f"matrix={matrix}", file=output)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
