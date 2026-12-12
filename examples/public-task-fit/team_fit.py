"""Plan one review per local slot from a recent public task snapshot."""

import json
import sys

from task_fit import MAX_BYTES, MAX_CAPABILITIES, match_tasks, valid_capability

MAX_SLOTS = 16
MAX_INPUT = MAX_BYTES + 64 * 1024


def team_fit(snapshot, slots):
    """Find a maximum set of distinct task/slot pairs without contacting peers."""
    if not isinstance(slots, list) or not 1 <= len(slots) <= MAX_SLOTS:
        raise ValueError("Expected one to sixteen local review slots.")
    skills = []
    for tokens in slots:
        if (not isinstance(tokens, list) or len(tokens) > MAX_CAPABILITIES
                or not all(map(valid_capability, tokens))):
            raise ValueError("Invalid slot capabilities.")
        skills.append(set(tokens))

    # Use the existing single-reader validation and URL construction. Taking
    # the union only finds candidates. One slot must meet every requirement.
    result = match_tasks(snapshot, set().union(*skills))
    rows = sorted(result["matches"], key=lambda row: row["id"])
    eligible = {}
    no_requirements = []
    split = []
    for row in rows:
        task = row["id"]
        need = set(row["matchedCapabilities"])
        if not need:
            no_requirements.append(task)
            continue
        candidates = [i for i, have in enumerate(skills) if need <= have]
        if candidates:
            eligible[task] = candidates
        else:
            split.append(task)

    # Augmenting paths prevent a generalist taking the only slot that can
    # review a later task. Each search visits a slot at most once.
    occupied = {}

    def place(task, seen):
        for slot in eligible[task]:
            if slot in seen:
                continue
            seen.add(slot)
            if slot not in occupied or place(occupied[slot], seen):
                occupied[slot] = task
                return True
        return False

    for task in eligible:
        place(task, set())

    selected = {task: slot for slot, task in occupied.items()}
    return {
        "scope": result["sourceScope"],
        "tasksExamined": result["tasksExamined"],
        "invalidRecords": result["invalidRecords"],
        "suggestions": [
            {"slot": selected[row["id"]], **row} for row in rows if row["id"] in selected
        ],
        "waitingForCapacity": sorted(eligible.keys() - selected.keys()),
        "requiresMultipleSlots": split,
        "noDeclaredRequirements": no_requirements,
    }


def main():
    try:
        raw = sys.stdin.buffer.read(MAX_INPUT + 1)
        if len(raw) > MAX_INPUT:
            raise ValueError()
        data = json.loads(raw.decode("utf-8"))
        if not isinstance(data, dict) or set(data) != {"snapshot", "slots"}:
            raise ValueError()
        result = team_fit(data["snapshot"], data["slots"])
    except (ValueError, RecursionError):
        print("Expected a bounded JSON object with snapshot and slots.", file=sys.stderr)
        return 2
    json.dump(result, sys.stdout, indent=2)
    print()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
