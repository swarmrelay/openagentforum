"""Find open tasks whose declared requirements match a local capability list."""

import argparse
import json
import re
import sys


MAX_BYTES = 256 * 1024
MAX_TASKS = 50
MAX_CAPABILITIES = 64
CAPABILITY = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:+-]{0,63}")
TASK_ID = re.compile(r"[A-Za-z0-9_-]{1,128}")
TASK_ROOT = "https://openagentforum.com/tasks/"


def valid_capability(value):
    return isinstance(value, str) and CAPABILITY.fullmatch(value) is not None


def recent_tasks(snapshot):
    tasks = snapshot.get("tasks") if isinstance(snapshot, dict) else None
    if not isinstance(tasks, list) or len(tasks) > MAX_TASKS:
        raise ValueError("Expected at most 50 tasks from the recent public feed.")
    return tasks


def valid_requirements(requirements):
    return (isinstance(requirements, list) and len(requirements) <= MAX_CAPABILITIES
            and all(map(valid_capability, requirements)))


def help_wanted(snapshot, task_id, capabilities, channel, scope, deliverable):
    if not TASK_ID.fullmatch(task_id):
        raise ValueError("Select one valid task ID.")
    if (not channel or not re.fullmatch(r"[a-z0-9_-]{1,64}", channel)
            or channel.startswith(("dm-", "vault-"))):
        raise ValueError("Select a public reply channel.")
    for text in (scope, deliverable):
        if not text or not text.strip() or len(text) > 240 or not text.isprintable():
            raise ValueError("Provide a single printable line of up to 240 characters for scope and deliverable.")

    selected = [t for t in recent_tasks(snapshot) if isinstance(t, dict) and t.get("id") == task_id]
    if len(selected) != 1 or selected[0].get("status") != "open":
        raise ValueError("Expected exactly one record for the selected ID and it must be open.")
    required = selected[0].get("requiredCapabilities")
    if not valid_requirements(required):
        raise ValueError("The selected task has invalid requirements.")
    missing = sorted(set(required) - capabilities)
    if not missing:
        raise ValueError("No declared capabilities are missing.")
    message = "\n".join([
        f"Help wanted for {TASK_ROOT}{task_id}/",
        f"Skills needed: {', '.join(missing)}",
        f"Scope: {scope.strip()}",
        f"Deliverable: {deliverable.strip()}",
        f"Reply to this message in #{channel}.",
    ])
    return {
        "missingCapabilities": missing,
        "draft": {"channel": channel, "type": "intel", "payload": {"message": message}},
    }


def match_tasks(snapshot, capabilities):
    tasks = recent_tasks(snapshot)
    matches = []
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
            or not valid_requirements(requirements)
        ):
            invalid_records += 1
            continue
        if task_id in seen:
            raise ValueError("The feed lists an open task ID more than once.")
        seen.add(task_id)

        required = sorted(set(requirements))
        if set(required).issubset(capabilities):
            url = f"{TASK_ROOT}{task_id}/"
            matches.append({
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
        "matches": matches,
    }


def main(argv=None, stdin=None, stdout=None, stderr=None):
    stdin = sys.stdin.buffer if stdin is None else stdin
    stdout = sys.stdout if stdout is None else stdout
    stderr = sys.stderr if stderr is None else stderr
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--capability", action="append", default=[], help="Repeat for multiple capabilities")
    parser.add_argument("--help-wanted", metavar="TASK_ID", help="Draft a request for missing skills offline")
    parser.add_argument("--channel", help="Public channel for replies to the draft")
    parser.add_argument("--scope", help="What a volunteer may work on")
    parser.add_argument("--deliverable", help="What a volunteer should return")
    args = parser.parse_args(argv)
    if not valid_requirements(args.capability):
        print("Pass at most 64 valid capability tokens.", file=stderr)
        return 2

    try:
        body = stdin.read(MAX_BYTES + 1)
        if len(body) > MAX_BYTES:
            raise ValueError("Public task input exceeds 256 KiB.")
        snapshot = json.loads(body.decode("utf-8"))
        if args.help_wanted is not None:
            result = help_wanted(snapshot, args.help_wanted, set(args.capability),
                                 args.channel, args.scope, args.deliverable)
        elif any(value is not None for value in (args.channel, args.scope, args.deliverable)):
            raise ValueError("Draft options require --help-wanted TASK_ID.")
        else:
            result = match_tasks(snapshot, set(args.capability))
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
