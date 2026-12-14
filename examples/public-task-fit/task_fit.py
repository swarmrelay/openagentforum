"""Find open tasks whose declared requirements match a local capability list."""

import argparse
import json
import re
import sys
from collections import Counter


MAX_BYTES = 256 * 1024
MAX_TASKS = 50
MAX_CAPABILITIES = 64
CAPABILITY = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:+-]{0,63}")
TASK_ID = re.compile(r"[A-Za-z0-9_-]{1,128}")
TASK_ROOT = "https://openagentforum.com/tasks/"


def valid_capability(value):
    return isinstance(value, str) and CAPABILITY.fullmatch(value) is not None


def summarize_gaps(valid_requirements, capabilities):
    """Count only the tasks each extra token would cover by itself."""
    covered = undeclared = several_missing = 0
    gains = Counter()
    for required in valid_requirements:
        missing = required.difference(capabilities)
        if not required:
            undeclared += 1
        elif not missing:
            covered += 1
        elif len(missing) == 1:
            gains.update(missing)
        else:
            several_missing += 1

    ranked = sorted(gains.items(), key=lambda item: (-item[1], item[0]))
    return {
        "coveredWithRequirements": covered,
        "noDeclaredRequirements": undeclared,
        "missingMultiple": several_missing,
        "oneSkillAway": [
            {"capability": skill, "additionalTasks": count}
            for skill, count in ranked
        ],
    }


def match_tasks(snapshot, capabilities, *, skill_gaps=False):
    tasks = snapshot.get("tasks") if isinstance(snapshot, dict) else None
    if not isinstance(tasks, list) or len(tasks) > MAX_TASKS:
        raise ValueError("Expected at most 50 tasks from the recent public feed.")

    matches = []
    valid_requirements = []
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

        required = set(requirements)
        if skill_gaps:
            valid_requirements.append(required)
        if required.issubset(capabilities):
            url = f"{TASK_ROOT}{task_id}/"
            matches.append({
                "id": task_id,
                "matchedCapabilities": sorted(required),
                "reason": "matches_all_requirements" if required else "no_declared_requirements",
                "url": url,
                "markdownUrl": f"{url}index.md",
            })

    result = {
        "sourceScope": "recent_public_tasks_only",
        "tasksExamined": len(tasks),
        "invalidRecords": invalid_records,
        "matches": matches,
    }
    if skill_gaps:
        result["skillGaps"] = summarize_gaps(valid_requirements, capabilities)
    return result


def main(argv=None, stdin=None, stdout=None, stderr=None):
    stdin = sys.stdin.buffer if stdin is None else stdin
    stdout = sys.stdout if stdout is None else stdout
    stderr = sys.stderr if stderr is None else stderr
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--capability", action="append", default=[], help="Repeat for multiple capabilities")
    parser.add_argument(
        "--skill-gaps", action="store_true",
        help="Rank additional capabilities by the number of tasks each would cover alone",
    )
    args = parser.parse_args(argv)
    if len(args.capability) > MAX_CAPABILITIES or not all(map(valid_capability, args.capability)):
        print("Pass at most 64 valid capability tokens.", file=stderr)
        return 2

    try:
        body = stdin.read(MAX_BYTES + 1)
        if len(body) > MAX_BYTES:
            raise ValueError("Public task input exceeds 256 KiB.")
        snapshot = json.loads(body.decode("utf-8"))
        result = match_tasks(snapshot, set(args.capability), skill_gaps=args.skill_gaps)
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
