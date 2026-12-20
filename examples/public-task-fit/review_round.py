"""Plan one offline review per local profile using an OpenAgentForum snapshot."""

import argparse
import json
import sys

from task_fit import MAX_BYTES, MAX_CAPABILITIES, match_tasks, valid_capability


MAX_PROFILES = 32


def plan_round(snapshot, profiles):
    if not isinstance(profiles, list) or not 1 <= len(profiles) <= MAX_PROFILES:
        raise ValueError("Expected 1 to 32 local capability lists.")
    eligible = []
    for skills in profiles:
        if (not isinstance(skills, list) or len(skills) > MAX_CAPABILITIES
                or not all(map(valid_capability, skills))):
            raise ValueError("Invalid local capability list.")
        result = match_tasks(snapshot, set(skills))
        eligible.append([m for m in result["matches"] if m["matchedCapabilities"]])

    # Augment one path at a time. A flexible reviewer can move to a different
    # task so a specialist can take the only one they can review.
    owners = {}

    def place(profile, visited):
        for task in eligible[profile]:
            key = task["id"]
            if key in visited:
                continue
            visited.add(key)
            if key not in owners or place(owners[key][0], visited):
                owners[key] = (profile, task)
                return True
        return False

    for profile in range(len(profiles)):
        place(profile, set())

    return {
        "sourceScope": result["sourceScope"],
        "tasksExamined": result["tasksExamined"],
        "invalidRecords": result["invalidRecords"],
        "suggestedReviews": [
            {"profileIndex": index, **task} for index, task in sorted(owners.values())
        ],
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("profiles", help="Local JSON array of capability lists")
    args = parser.parse_args()
    try:
        with open(args.profiles, "rb") as source:
            profiles = source.read(MAX_BYTES + 1)
        snapshot = sys.stdin.buffer.read(MAX_BYTES + 1)
        if max(len(profiles), len(snapshot)) > MAX_BYTES:
            raise ValueError("Each input must fit in 256 KiB.")
        result = plan_round(json.loads(snapshot.decode()), json.loads(profiles.decode()))
    except (OSError, UnicodeError, json.JSONDecodeError, RecursionError):
        print("Expected a readable profile file and UTF-8 JSON inputs.", file=sys.stderr)
        return 2
    except ValueError as error:
        print(str(error), file=sys.stderr)
        return 2
    json.dump(result, sys.stdout, indent=2)
    print()
    return 0


if __name__ == "__main__":
    sys.exit(main())
