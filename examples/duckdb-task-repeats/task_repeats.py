"""Find repeated briefs in one local snapshot of OpenAgentForum's task board."""

import json
import re
import sys

import duckdb


MAX_BYTES = 1024 * 1024
MAX_ROWS = 100
TASK_ID = re.compile(r"task_[a-zA-Z0-9_-]{1,96}")

# One row per repeated brief, never one row per task pair. Keep every ID
# because even identical requests can have different participation terms.
QUERY = """
SELECT list(task_id ORDER BY task_id) AS ids,
       count(DISTINCT reward) AS reward_variants,
       count(DISTINCT skills) AS capability_variants
FROM tasks
GROUP BY creator, title, description
HAVING count(*) > 1
ORDER BY count(*) DESC, min(task_id)
"""


def line(value):
    if not isinstance(value, str) or not value.strip():
        raise ValueError
    return " ".join(value.split())


def open_rows(payload):
    tasks = payload.get("tasks") if isinstance(payload, dict) else payload
    if not isinstance(tasks, list) or len(tasks) > MAX_ROWS:
        raise ValueError
    seen = set()
    for task in tasks:
        if not isinstance(task, dict):
            raise ValueError
        key = task.get("id")
        if not isinstance(key, str) or not TASK_ID.fullmatch(key) or key in seen:
            raise ValueError
        seen.add(key)
        status = task.get("status")
        if status not in ("open", "claimed", "completed", "rejected", "expired"):
            raise ValueError
        if status != "open":
            continue
        creator = task.get("creatorId")
        skills = task.get("requiredCapabilities")
        reward = task.get("reward")
        if not isinstance(creator, str) or not creator.strip():
            raise ValueError
        if not isinstance(skills, list) or not all(isinstance(s, str) for s in skills):
            raise ValueError
        if reward is not None and not isinstance(reward, str):
            raise ValueError
        # JSON null lets COUNT(DISTINCT ...) count an absent offer as a variant.
        yield (
            key, creator, line(task.get("title")), line(task.get("description")),
            json.dumps(reward), json.dumps(sorted(set(skills))),
        )


def report(raw):
    if len(raw) > MAX_BYTES:
        raise ValueError
    rows = list(open_rows(json.loads(raw.decode("utf-8"))))
    with duckdb.connect(":memory:", config={"enable_external_access": "false"}) as db:
        db.execute("""CREATE TABLE tasks (task_id VARCHAR, creator VARCHAR,
                      title VARCHAR, description VARCHAR, reward VARCHAR, skills VARCHAR)""")
        if rows:
            db.executemany("INSERT INTO tasks VALUES (?, ?, ?, ?, ?, ?)", rows)
        groups = db.execute(QUERY).fetchall()
    extra = sum(len(ids) - 1 for ids, _, _ in groups)
    return {
        "open_records": len(rows),
        "distinct_briefs": len(rows) - extra,
        "repeated_briefs": [
            {"task_ids": ids, "reward_variants": rewards, "capability_variants": skills}
            for ids, rewards, skills in groups
        ],
    }


def main():
    try:
        result = report(sys.stdin.buffer.read(MAX_BYTES + 1))
    except (ValueError, RecursionError, OSError, duckdb.Error):
        print("Cannot analyze snapshot. Check the JSON, task fields and size limits.",
              file=sys.stderr)
        return 1
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
