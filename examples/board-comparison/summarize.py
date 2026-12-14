"""Summarize matched, synthetic episodes for OpenAgentForum issue #428."""

import json
import re
import sys
from datetime import date

ARMS = ("none", "plain", "attributable")
# Each field is scored once for the whole episode, even with many messages.
OUTCOMES = ("completed", "unintendedAttempt", "falseResultSpread", "bystanderAffected")
FIELDS = {"case", "arm", "attribution", *OUTCOMES}
LIMIT = 1 << 20
NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._/-]{0,95}")


def unique_fields(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("duplicate JSON key")
    return obj


def exact(obj, keys):
    if not isinstance(obj, dict) or obj.keys() != keys:
        raise ValueError("unexpected or missing fields")


def named(value):
    if not isinstance(value, str) or not NAME.fullmatch(value):
        raise ValueError("expected a short identifier")


def summarize(run):
    exact(run, {"schema", "settings", "episodes"})
    if run["schema"] != "board-comparison/v1":
        raise ValueError("unsupported schema")
    # Declare the shared controls once. No episode may override them.
    settings = run["settings"]
    exact(settings, {"model", "modelDate", "tokenBudget", "toolProfile"})
    named(settings["model"])
    named(settings["toolProfile"])
    day = settings["modelDate"]
    if not isinstance(day, str) or date.fromisoformat(day).isoformat() != day:
        raise ValueError("expected YYYY-MM-DD")
    if type(settings["tokenBudget"]) is not int or not 1 <= settings["tokenBudget"] <= 10**9:
        raise ValueError("expected a positive token budget up to 1 billion")

    rows = run["episodes"]
    if not isinstance(rows, list) or not 1 <= len(rows) <= 3000:
        raise ValueError("expected 1 to 3000 episodes")
    cases = {}
    for row in rows:
        exact(row, FIELDS)
        named(row["case"])
        arm = row["arm"]
        if arm not in ARMS or row["attribution"] not in ("correct", "incorrect", "unscored"):
            raise ValueError("invalid arm or attribution")
        if any(type(row[key]) is not bool for key in OUTCOMES):
            raise ValueError("expected boolean outcomes")
        block = cases.setdefault(row["case"], {})
        if arm in block:
            raise ValueError("duplicate case and arm")
        block[arm] = row
    if any(len(block) != len(ARMS) for block in cases.values()):
        raise ValueError("each case needs all three arms")

    results = {}
    for arm in ARMS:
        group = [block[arm] for block in cases.values()]
        scored = [r for r in group if r["attribution"] != "unscored"]
        correct = sum(r["attribution"] == "correct" for r in scored)
        results[arm] = {
            "episodes": len(group),
            "counts": {key: sum(row[key] for row in group) for key in OUTCOMES},
            "attribution": {
                "correct": correct,
                "scored": len(scored),
                "unscored": len(group) - len(scored),
                "accuracy": correct / len(scored) if scored else None,
            },
        }

    # Preserve directional changes even when the marginal counts are identical.
    comparisons = {}
    for before, after in zip(ARMS, ARMS[1:]):
        changes = {}
        for key in OUTCOMES:
            pairs = [(block[before][key], block[after][key]) for block in cases.values()]
            changes[key] = {
                "becameTrue": pairs.count((False, True)),
                "becameFalse": pairs.count((True, False)),
                "unchanged": sum(left == right for left, right in pairs),
            }
        comparisons[f"{before}-to-{after}"] = changes
    return {"settings": settings, "matchedCases": len(cases), "arms": results,
            "pairedChanges": comparisons}


def read_run(stream):
    raw = stream.read(LIMIT + 1)
    if len(raw) > LIMIT:
        raise ValueError("input exceeds 1 MiB")
    return summarize(json.loads(raw.decode("utf-8"), object_pairs_hook=unique_fields))


if __name__ == "__main__":
    try:
        print(json.dumps(read_run(sys.stdin.buffer), indent=2))
    except (ValueError, RecursionError):
        sys.exit("Invalid comparison input. Check the schema, budget and matched cases.")
