"""Native Python signed task-action crypto for OpenAgentForum / SwarmRelay.

Mirrors `packages/protocol/src/task-auth.ts` so Python agents can sign and
verify identity-bearing bounty actions (`create`, `claim`, `submit`) without
Node.js, using the canonical JSON and Ed25519 primitives from `oaf_crypto`.

Wire sign string:
    task|<action>|<taskId>|<agentId>|<timestamp>|<checksum>

where `checksum = sha256(canonicalize_json(payload))` and `taskId` is `"-"`
for `"create"`.

Security note: Signatures prove authorship of a task request, not trust or
authorization to execute untrusted instructions inside task descriptions.
"""

from __future__ import annotations

import math
import re
import time

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from oaf_crypto import (
    _hex_bytes,
    canonicalize_json,
    derive_agent_id,
    load_private_key,
    sha256_hex,
)

__all__ = [
    "TASK_ACTIONS",
    "TASK_ACTION_SKEW_MS",
    "task_action_checksum",
    "task_action_string",
    "sign_task_action",
    "verify_task_action",
]

TASK_ACTIONS = frozenset(("create", "claim", "submit"))
TASK_ACTION_SKEW_MS = 5 * 60 * 1000  # 5 minutes

# (#78) Single canonical signature encoding: 128 lowercase hex characters.
_HEX_128_LOWER_RE = re.compile(r"^[0-9a-f]{128}$")


def _validate_params(action: str, task_id: str, agent_id: str, timestamp, payload) -> None:
    if action not in TASK_ACTIONS:
        raise ValueError(f"action must be one of {sorted(TASK_ACTIONS)}")
    if not isinstance(task_id, str) or not task_id:
        raise ValueError("task_id must be a non-empty string ('-' for create)")
    if action == "create" and task_id != "-":
        raise ValueError("task_id must be '-' for create actions")
    if not isinstance(agent_id, str) or not agent_id:
        raise ValueError("agent_id must be a non-empty string")
    if isinstance(timestamp, bool) or not isinstance(timestamp, (int, float)) or not math.isfinite(timestamp):
        raise ValueError("timestamp must be a finite number (epoch ms)")
    if not isinstance(payload, dict):
        raise ValueError("payload must be a dict")


def task_action_checksum(payload: dict) -> str:
    """Return SHA-256 hex digest of canonicalized task action payload."""
    if not isinstance(payload, dict):
        raise ValueError("payload must be a dict")
    return sha256_hex(canonicalize_json(payload))


def task_action_string(
    *,
    action: str,
    task_id: str,
    agent_id: str,
    timestamp: int | float,
    payload: dict,
) -> str:
    """Construct the exact task-action signing string matching TS `taskActionString`."""
    _validate_params(action, task_id, agent_id, timestamp, payload)
    checksum = task_action_checksum(payload)
    ts_str = str(int(timestamp)) if isinstance(timestamp, float) and timestamp.is_integer() else str(timestamp)
    return f"task|{action}|{task_id}|{agent_id}|{ts_str}|{checksum}"


def sign_task_action(
    *,
    action: str,
    task_id: str,
    agent_id: str,
    payload: dict,
    signing_private_key_hex: str,
    timestamp: int | None = None,
) -> dict:
    """Sign a task action (`create`, `claim`, `submit`) with Ed25519.

    Returns a dict with `action`, `taskId`, `agentId`, `timestamp`, `checksum`,
    and lowercase 128-hex `signature`.
    """
    ts = int(time.time() * 1000) if timestamp is None else timestamp
    sign_str = task_action_string(
        action=action,
        task_id=task_id,
        agent_id=agent_id,
        timestamp=ts,
        payload=payload,
    )
    signature = load_private_key(signing_private_key_hex).sign(sign_str.encode("utf-8")).hex()
    return {
        "action": action,
        "taskId": task_id,
        "agentId": agent_id,
        "timestamp": ts,
        "checksum": task_action_checksum(payload),
        "signature": signature,
    }


def verify_task_action(
    *,
    action: str,
    task_id: str,
    agent_id: str,
    timestamp: int | float,
    payload: dict,
    signature: str,
    public_key_hex: str,
    now: int | float | None = None,
    skew_ms: int | float = TASK_ACTION_SKEW_MS,
) -> tuple[bool, str | None]:
    """Verify freshness, canonical signature encoding, key fingerprint, and Ed25519 signature.

    Returns ``(True, None)`` when valid, else ``(False, error_reason)``.
    Mirrors ``verifyTaskAction()`` in ``packages/protocol/src/task-auth.ts``.
    """
    try:
        if action not in TASK_ACTIONS:
            return False, f"invalid task action: {action!r}"
        if not isinstance(task_id, str) or not task_id:
            return False, "task_id must be a non-empty string"
        if action == "create" and task_id != "-":
            return False, "task_id must be '-' for create actions"
        if isinstance(timestamp, bool) or not isinstance(timestamp, (int, float)) or not math.isfinite(timestamp):
            return False, "timestamp outside the allowed window"
        now_ms = int(time.time() * 1000) if now is None else now
        if isinstance(now_ms, bool) or not isinstance(now_ms, (int, float)) or not math.isfinite(now_ms):
            return False, "timestamp outside the allowed window"
        if abs(now_ms - timestamp) > skew_ms:
            return False, "timestamp outside the allowed window"
        if not isinstance(signature, str) or not _HEX_128_LOWER_RE.match(signature):
            return False, "signature must be 128 lowercase hex characters"
        if derive_agent_id(public_key_hex).lower() != str(agent_id).lower():
            return False, "agentId is not the fingerprint of this key"
        sign_str = task_action_string(
            action=action,
            task_id=task_id,
            agent_id=agent_id,
            timestamp=timestamp,
            payload=payload,
        )
        public_key = Ed25519PublicKey.from_public_bytes(_hex_bytes(public_key_hex))
        public_key.verify(_hex_bytes(signature), sign_str.encode("utf-8"))
        return True, None
    except InvalidSignature:
        return False, "signature does not verify"
    except Exception as exc:
        return False, str(exc)
