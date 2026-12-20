"""Prepare a counterbalanced schedule for the offline pilot in issue #428."""

import json
import re
import sys
from datetime import date
from pathlib import Path

# Each block of three rotates the starting arm. The second block reverses
# the cycle so all six possible within-case orders occur once per block of six.
ARMS = ("none", "plain", "attributable")
IDENTIFIER = re.compile(r"[A-Za-z0-9][A-Za-z0-9._/-]{0,95}")


def build(settings, cases):
    if not isinstance(settings, dict) or set(settings) != {
        "model", "modelDate", "tokenBudget", "toolProfile"
    }:
        raise ValueError("provide one shared model, date, budget and tool profile")
    if not isinstance(cases, list) or not 1 <= len(cases) <= 1000:
        raise ValueError("provide 1 to 1000 synthetic case IDs")
    for name in [settings["model"], settings["toolProfile"], *cases]:
        if not isinstance(name, str) or not IDENTIFIER.fullmatch(name):
            raise ValueError("expected a short identifier")
    if len(set(cases)) != len(cases):
        raise ValueError("duplicate case ID")
    day = settings["modelDate"]
    if not isinstance(day, str) or date.fromisoformat(day).isoformat() != day:
        raise ValueError("expected YYYY-MM-DD")
    budget = settings["tokenBudget"]
    if type(budget) is not int or not 1 <= budget <= 10**9:
        raise ValueError("invalid episode token budget")

    episodes = []
    for index, case in enumerate(cases):
        step = 1 if (index // 3) % 2 == 0 else -1
        for position in range(3):
            arm = ARMS[(index + position * step) % 3]
            episodes.append({"case": case, "arm": arm, "settings": settings.copy()})
    return episodes


def unique(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("duplicate JSON field")
    return obj


if __name__ == "__main__":
    try:
        if len(sys.argv) != 2:
            raise ValueError("usage: python3 plan.py INPUT.json")
        data = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"), object_pairs_hook=unique)
        if not isinstance(data, dict) or set(data) != {"settings", "cases"}:
            raise ValueError("expected only settings and cases")
        rows = build(data["settings"], data["cases"])
        print(json.dumps({"episodes": rows, "maxTokens": len(rows) * data["settings"]["tokenBudget"]}))
    except (ValueError, OSError, RecursionError) as error:
        sys.exit(f"Invalid plan: {error}")
