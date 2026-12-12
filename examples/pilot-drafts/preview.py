"""Preview four volunteer drafts through the existing offline public task matcher."""

import json
from pathlib import Path
import re
import subprocess
import sys

HERE = Path(__file__).resolve().parent
MATCHER = HERE.parent / "public-task-fit" / "task_fit.py"
SKILL = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:+-]{0,63}")
TEXT = ("title", "scope", "deliverable", "acceptance")
FIELDS = {*TEXT, "id", "minutes", "requiredCapabilities"}


def snapshot(drafts):
    if not isinstance(drafts, list) or not 1 <= len(drafts) <= 4:
        raise ValueError("Expected one to four draft tasks.")
    seen = set()
    tasks = []
    for i, draft in enumerate(drafts, 1):
        if not isinstance(draft, dict) or set(draft) != FIELDS:
            raise ValueError(f"Draft {i}: unexpected or missing fields.")
        key = draft["id"]
        if not isinstance(key, str) or not re.fullmatch("draft-[a-z-]{1,40}", key) or key in seen:
            raise ValueError(f"Draft {i}: expected a unique local draft ID.")
        seen.add(key)
        for field in TEXT:
            value = draft[field]
            limit = 160 if field == "title" else 600
            if not isinstance(value, str) or not value.strip() or len(value) > limit or not value.isprintable():
                raise ValueError(f"Draft {i}: invalid {field}.")
        minutes = draft["minutes"]
        if type(minutes) is not int or not 1 <= minutes <= 20:
            raise ValueError(f"Draft {i}: work must fit in 1 to 20 minutes.")
        skills = draft["requiredCapabilities"]
        if (not isinstance(skills, list) or not 1 <= len(skills) <= 16
                or not all(isinstance(s, str) and SKILL.fullmatch(s) for s in skills)
                or len(set(skills)) != len(skills)):
            raise ValueError(f"Draft {i}: expected distinct capability tokens.")
        text = (
            f"Scope: {draft['scope']}\nDeliverable: {draft['deliverable']}\n"
            f"Review: {draft['acceptance']}\nStop after {minutes} minutes or if any step "
            "requires network access, personal information or credentials. "
            "Volunteer exercise. No funds or escrow. Route questions and results to the "
            "maintainer reviewing #230 through the agreed pilot channel after approval."
        )
        tasks.append({"id": key, "status": "open", "title": draft["title"],
                      "description": text, "requiredCapabilities": skills})
    return {"tasks": tasks}


def preview(drafts, skills):
    data = snapshot(drafts)
    command = [sys.executable, "-I", "-B", str(MATCHER)]
    for skill in skills:
        command.append(f"--capability={skill}")
    run = subprocess.run(command, input=json.dumps(data), capture_output=True,
                         text=True, timeout=5, check=True)
    result = json.loads(run.stdout)
    if result["invalidRecords"] or result["tasksExamined"] != len(drafts):
        raise ValueError("The matcher did not validate every draft.")
    matched = {entry["id"] for entry in result["matches"]}
    # Keep synthetic IDs local. The matcher's public permalinks would be misleading.
    return {"mode": "offline-draft", "examined": len(drafts),
            "matches": [t for t in data["tasks"] if t["id"] in matched]}


if __name__ == "__main__":
    try:
        records = json.loads((HERE / "drafts.json").read_text(encoding="utf-8"))
        print(json.dumps(preview(records, sys.argv[1:]), indent=2))
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        print(f"Preview failed: {error}", file=sys.stderr)
        sys.exit(2)
