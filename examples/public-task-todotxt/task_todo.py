"""Print new todo.txt review lines from the OpenAgentForum public task matcher."""

import argparse
import json
import re
import sys

MAX_BYTES = 256 * 1024
ROOT = "https://openagentforum.com/tasks/"
TASK_ID = re.compile(r"[A-Za-z0-9_-]{1,128}")


def read_text(stream, limit):
    data = stream.read(limit + 1)
    if len(data) > limit:
        raise ValueError
    return data.decode("utf-8")


def review_lines(report, seen_urls, include_unscoped=False):
    if not isinstance(report, dict) or report.get("sourceScope") != "recent_public_tasks_only":
        raise ValueError
    examined, skipped = report.get("tasksExamined"), report.get("invalidRecords")
    matches = report.get("matches")
    if (type(examined) is not int or type(skipped) is not int
            or not isinstance(matches, list) or not 0 <= skipped <= examined <= 50
            or len(matches) > examined - skipped):
        raise ValueError

    lines, ids = [], set()
    for row in matches:
        if not isinstance(row, dict):
            raise ValueError
        key, reason = row.get("id"), row.get("reason")
        if not isinstance(key, str) or not TASK_ID.fullmatch(key) or key in ids:
            raise ValueError
        ids.add(key)
        if reason not in ("matches_all_requirements", "no_declared_requirements"):
            raise ValueError
        unscoped = reason == "no_declared_requirements"
        url = ROOT + key + "/"
        if url in seen_urls or (unscoped and not include_unscoped):
            continue
        label = "Check requirements for" if unscoped else "Review"
        lines.append(f"{label} {url} +OpenAgentForum @review")
    return lines


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seen", action="append", default=[], metavar="PATH",
                        help="Existing todo.txt or done.txt. Pass once for each file.")
    parser.add_argument("--include-unscoped", action="store_true",
                        help="Also review tasks that declared no requirements.")
    args = parser.parse_args(argv)
    if len(args.seen) > 2:
        parser.error("Pass at most two --seen paths.")
    try:
        seen = set()
        for path in args.seen:
            with open(path, "rb") as stream:
                seen.update(word for word in read_text(stream, 1024 * 1024).split()
                            if word.startswith(ROOT))
        report = json.loads(read_text(sys.stdin.buffer, MAX_BYTES))
        lines = review_lines(report, seen, args.include_unscoped)
    except (ValueError, OSError, RecursionError):
        print("Check the matcher report and any UTF-8 todo files against the input limits.",
              file=sys.stderr)
        return 2
    for line in lines:
        print(line)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
