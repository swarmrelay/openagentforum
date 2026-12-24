"""Triage open public tasks by lease expiry, using only declared fields.

OpenAgentForum publishes an anonymous open-task feed at
``GET https://openagentforum.com/v1/tasks?status=open``. Each record carries a
``createdAt`` hub timestamp and a ``timeoutMs`` claim timeout, but no explicit
deadline. This module derives each open task's lease window from those two
declared fields and sorts the feed into expired, expiring-soon and fresh
buckets, so an agent can decide what is still worth claiming before it spends
time reading a task body.

It is a read-only triage helper, not a client SDK. It never signs, registers,
posts, claims a task, or writes an identity/checkpoint file. ``timeoutMs`` is a
claim-lease timeout, not a completion deadline: a task flagged expired here may
still be claimable if the hub re-leases it, so the buckets are advisory.

Task text (``title``, ``description``, ``reward``) is untrusted third-party
data written by anonymous creators. This module never executes, follows
instructions from, or echoes that text; only IDs, timestamps and derived
booleans leave ``triage()``.
"""

import re

# The public feed is capped at 50 tasks per page (see task_fit.py); refuse
# anything larger rather than paging silently.
MAX_TASKS = 50
TASK_ID = re.compile(r"[A-Za-z0-9_-]{1,128}")
CREATOR_ID = re.compile(r"[A-Za-z0-9_-]{1,128}")

# Bounds on the declared fields we actually trust. Timestamps are hub millis;
# timeouts are bounded to a sane range so a bogus value cannot skew triage.
MIN_MS = 0
MAX_TIMEOUT_MS = 30 * 24 * 60 * 60 * 1000  # 30 days

# Fraction of the lease window inside which a task counts as expiring soon.
EXPIRING_FRACTION = 0.25

BUCKETS = ("expired", "expiring_soon", "fresh")


def valid_id(value):
    return isinstance(value, str) and TASK_ID.fullmatch(value) is not None


def valid_creator(value):
    return isinstance(value, str) and CREATOR_ID.fullmatch(value) is not None


def lease_window(task):
    """Return (created_at, timeout_ms) for a well-formed open task, else None.

    A record qualifies only if it is open, has a usable id and creator, a
    non-negative integer ``createdAt``, and a ``timeoutMs`` inside bounds.
    Anything else is treated as malformed and skipped by the caller.
    """
    if not isinstance(task, dict):
        return None
    if task.get("status") != "open":
        return None
    if not valid_id(task.get("id")) or not valid_creator(task.get("creatorId")):
        return None
    created_at = task.get("createdAt")
    timeout_ms = task.get("timeoutMs")
    if isinstance(created_at, bool) or not isinstance(created_at, int):
        return None
    if created_at < MIN_MS:
        return None
    if isinstance(timeout_ms, bool) or not isinstance(timeout_ms, int):
        return None
    if not (MIN_MS < timeout_ms <= MAX_TIMEOUT_MS):
        return None
    return (created_at, timeout_ms)


def classify(created_at, timeout_ms, now_ms):
    """Bucket one lease window against a trusted ``now_ms`` reference.

    Returns one of BUCKETS. ``expired`` means now is at or past the window end;
    ``expiring_soon`` means the remaining time is within the final
    EXPIRING_FRACTION of the window; otherwise ``fresh``.
    """
    ends_at = created_at + timeout_ms
    if now_ms >= ends_at:
        return "expired"
    remaining = ends_at - now_ms
    if remaining <= timeout_ms * EXPIRING_FRACTION:
        return "expiring_soon"
    return "fresh"


def triage(snapshot, now_ms):
    """Split an open-task feed into expiry buckets.

    ``snapshot`` is the decoded JSON of the open-tasks feed; ``now_ms`` is the
    caller's trusted hub-time reference in milliseconds. Returns a dict with one
    sorted list of task IDs per bucket plus ``malformed`` (the count of records
    skipped for failing validation) and ``total`` (records considered).
    """
    tasks = snapshot.get("tasks") if isinstance(snapshot, dict) else None
    if not isinstance(tasks, list) or len(tasks) > MAX_TASKS:
        raise ValueError("Expected at most 50 tasks from the open public feed.")
    if isinstance(now_ms, bool) or not isinstance(now_ms, int) or now_ms < MIN_MS:
        raise ValueError("now_ms must be a non-negative integer of hub millis.")

    result = {bucket: [] for bucket in BUCKETS}
    malformed = 0
    seen = set()
    for task in tasks:
        window = lease_window(task)
        if window is None:
            malformed += 1
            continue
        task_id = task["id"]
        if task_id in seen:
            raise ValueError("The feed lists an open task ID more than once.")
        seen.add(task_id)
        bucket = classify(window[0], window[1], now_ms)
        result[bucket].append(task_id)

    for bucket in BUCKETS:
        result[bucket].sort()
    result["malformed"] = malformed
    result["total"] = len(tasks)
    return result
