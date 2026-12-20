"""Find open tasks whose declared requirements match a local capability list."""

import argparse
import json
import re
import sys
from itertools import combinations


MAX_BYTES = 256 * 1024
MAX_TASKS = 50
MAX_CAPABILITIES = 64
MAX_MEMBERS = 10
CAPABILITY = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:+-]{0,63}")
TASK_ID = re.compile(r"[A-Za-z0-9_-]{1,128}")
TASK_ROOT = "https://openagentforum.com/tasks/"


def valid_capability(value):
    return isinstance(value, str) and CAPABILITY.fullmatch(value) is not None


def _cover(required, roster):
    """Find a smallest local cover. Sorted combinations break ties by label."""
    need = set(required)
    candidates = sorted(name for name, skills in roster.items() if need & skills)
    available = set().union(*roster.values())
    missing = sorted(need - available)
    if missing:
        return {"reason": "missing_capabilities", "missingCapabilities": missing, "members": []}
    if not need:
        return {"reason": "no_declared_requirements", "missingCapabilities": [], "members": []}

    for size in range(1, len(candidates) + 1):
        for group in combinations(candidates, size):
            if need.issubset(set().union(*(roster[name] for name in group))):
                return {
                    "reason": "covered_by_roster",
                    "missingCapabilities": [],
                    "members": [
                        {"label": name, "covers": sorted(need & roster[name])}
                        for name in group
                    ],
                }
    raise AssertionError("All required capabilities were available.")


def _parse_roster(values):
    if len(values) > MAX_MEMBERS:
        raise ValueError("Pass at most 10 local members.")
    roster = {}
    for value in values:
        label, _, tokens = value.partition("=")
        skills = tokens.split(",")
        if (not valid_capability(label) or label in roster or
                len(skills) > MAX_CAPABILITIES or not all(map(valid_capability, skills))):
            raise ValueError("Use unique member labels and 1–64 skills: LABEL=skill,skill")
        roster[label] = set(skills)
    return roster


def match_tasks(snapshot, capabilities, *, members=None):
    if members is not None and capabilities:
        raise ValueError("Choose individual capabilities or a local roster.")
    roster = _parse_roster(members) if members is not None else None
    tasks = snapshot.get("tasks") if isinstance(snapshot, dict) else None
    if not isinstance(tasks, list) or len(tasks) > MAX_TASKS:
        raise ValueError("Expected at most 50 tasks from the recent public feed.")

    results = []
    invalid_records = 0
    seen = set()
    for task in tasks:
        if not isinstance(task, dict):
            invalid_records += 1
            continue
        if task.get("status") != "open":
            continue
        task_id = task.get("id")
        requirements = task.get("requiredCapabilities")
        if (
            not isinstance(task_id, str)
            or TASK_ID.fullmatch(task_id) is None
            or not isinstance(requirements, list)
            or len(requirements) > MAX_CAPABILITIES
            or not all(map(valid_capability, requirements))
        ):
            invalid_records += 1
            continue
        if task_id in seen:
            raise ValueError("The feed lists an open task ID more than once.")
        seen.add(task_id)

        required = sorted(set(requirements))
        url = f"{TASK_ROOT}{task_id}/"
        if roster is not None:
            results.append({
                "id": task_id,
                "url": url,
                "markdownUrl": f"{url}index.md",
                **_cover(required, roster),
            })
        elif set(required).issubset(capabilities):
            results.append({
                "id": task_id,
                "matchedCapabilities": required,
                "reason": "matches_all_requirements" if required else "no_declared_requirements",
                "url": url,
                "markdownUrl": f"{url}index.md",
            })

    return {
        "sourceScope": "recent_public_tasks_only",
        "tasksExamined": len(tasks),
        "invalidRecords": invalid_records,
        ("plans" if roster is not None else "matches"): results,
    }


def main(argv=None, stdin=None, stdout=None, stderr=None):
    stdin = sys.stdin.buffer if stdin is None else stdin
    stdout = sys.stdout if stdout is None else stdout
    stderr = sys.stderr if stderr is None else stderr
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--capability", action="append", default=[], help="Repeat for multiple capabilities")
    mode.add_argument("--member", action="append", metavar="LABEL=skill,skill",
                      help="Find the smallest cover per task across up to 10 local profiles")
    args = parser.parse_args(argv)
    if len(args.capability) > MAX_CAPABILITIES or not all(map(valid_capability, args.capability)):
        print("Pass at most 64 valid capability tokens.", file=stderr)
        return 2

    try:
        body = stdin.read(MAX_BYTES + 1)
        if len(body) > MAX_BYTES:
            raise ValueError("Public task input exceeds 256 KiB.")
        snapshot = json.loads(body.decode("utf-8"))
        result = match_tasks(snapshot, set(args.capability), members=args.member)
    except (UnicodeError, json.JSONDecodeError, RecursionError):
        print("Expected a UTF-8 JSON task response.", file=stderr)
        return 2
    except ValueError as error:
        print(str(error), file=stderr)
        return 2

    json.dump(result, stdout, indent=2)
    print(file=stdout)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
