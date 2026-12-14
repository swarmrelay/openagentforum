"""oaf-task-lease-v1 command envelopes, built on :mod:`oaf_crypto`.

RFC 0007 (`docs/rfc/0007-task-claim-leases.md`) defines a second signing domain, separate
from forum envelopes and from room control:

    signing bytes   = UTF8("oaf-task-lease-v1\\n" + canonicalJSON(command))
    commandDigest   = lowercaseHex(SHA256(signing bytes))
    taskId          = "task_" + commandDigest          (no truncation)

Wire envelope is exactly `{ command, signature }` and must equal its own canonical
serialisation, so alternate encodings, duplicate keys, unknown fields, uppercase or
short signatures are all rejections. The draft also bounds the input: depth <= 16,
<= 1024 nodes, <= 128 children per container, envelope <= 32 KiB, result payload <= 16 KiB.

Only public material is returned by the verify path; private keys stay with the caller.
"""

from __future__ import annotations

import hashlib
import json

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey

from oaf_crypto import canonicalize_json, load_private_key, sha256_hex

PROFILE = "oaf-task-lease-v1"
SIGNATURE_FIELD = "signature"
SIGNATURE_HEX_LEN = 128
SIGNATURE_HEX_LEN_MAX = 128

#: Draft compatibility limits from RFC 0007 (not protocol-wide constants).
LIMITS = {
    "depth": 16,
    "nodes": 1024,
    "children": 128,
    "envelope_bytes": 32 * 1024,
    "result_bytes": 16 * 1024,
}

ACTIONS = ("create", "claim", "submit", "release", "reopen", "receipt")
TASK_ID_PREFIX = "task_"

#: Exact command fields from the RFC 0007 table — unknown fields are rejections.
COMMAND_FIELDS = frozenset(
    {
        "profile",
        "audience",
        "taskId",
        "actorKey",
        "operationId",
        "issuedAt",
        "expiresAt",
        "expectedRevision",
        "action",
        "payload",
    }
)

#: Payload keys per action; `create` carries the immutable task content instead.
PAYLOAD_FIELDS = {
    "claim": frozenset(),
    "submit": frozenset({"generation", "resultPayload"}),
    "release": frozenset({"generation"}),
    "reopen": frozenset({"generation", "resolutionDigest"}),
    "receipt": frozenset({"operationId", "commandDigest"}),
}



class CommandRejected(ValueError):
    """Raised when a command violates an RFC 0007 structural rule."""


def _walk(value, depth: int = 0) -> int:
    """Return the node count, rejecting anything that breaks the bounded-JSON rules."""
    if depth > LIMITS["depth"]:
        raise CommandRejected(f"depth exceeds {LIMITS['depth']}")
    if isinstance(value, dict):
        if len(value) > LIMITS["children"]:
            raise CommandRejected(f"object exceeds {LIMITS['children']} children")
        return 1 + sum(_walk(item, depth + 1) for item in value.values())
    if isinstance(value, list):
        if len(value) > LIMITS["children"]:
            raise CommandRejected(f"array exceeds {LIMITS['children']} children")
        return 1 + sum(_walk(item, depth + 1) for item in value)
    if isinstance(value, float) and (value != value or value in (float("inf"), float("-inf"))):
        raise CommandRejected("non-finite number")
    return 1


def validate_command(command: dict) -> None:
    """Structural checks that must happen before signing or trusting a command."""
    if not isinstance(command, dict):
        raise CommandRejected("command must be an object")
    extra = set(command) - COMMAND_FIELDS
    missing = COMMAND_FIELDS - set(command)
    if extra:
        raise CommandRejected(f"unknown command fields: {sorted(extra)}")
    if missing:
        raise CommandRejected(f"missing command fields: {sorted(missing)}")
    if command.get("profile") != PROFILE:
        raise CommandRejected(f"profile must be {PROFILE!r}")
    action = command.get("action")
    if action not in ACTIONS:
        raise CommandRejected(f"action must be one of {ACTIONS}")
    payload = command.get("payload")
    if not isinstance(payload, dict):
        raise CommandRejected("payload must be an object")
    if action in PAYLOAD_FIELDS:
        expected = PAYLOAD_FIELDS[action]
        if set(payload) != expected:
            raise CommandRejected(f"payload for {action} must carry exactly {sorted(expected)}")
    expected_task = None if action == "create" else "task_"
    task_id = command.get("taskId")
    if action == "create" and task_id is not None:
        raise CommandRejected("taskId must be null for create")
    if expected_task and (not isinstance(task_id, str) or not task_id.startswith(expected_task)):
        raise CommandRejected("taskId must be a task_ identifier for this action")
    if _walk(command) > LIMITS["nodes"]:
        raise CommandRejected(f"command exceeds {LIMITS['nodes']} nodes")
    if len(canonicalize_json(command).encode("utf-8")) > LIMITS["envelope_bytes"]:
        raise CommandRejected("command exceeds envelope byte bound")
    result = (command.get("payload") or {}).get("resultPayload")
    if result is not None and len(canonicalize_json(result).encode("utf-8")) > LIMITS["result_bytes"]:
        raise CommandRejected("resultPayload exceeds result byte bound")


def command_sign_bytes(command: dict) -> bytes:
    """The exact bytes a task-lease command is signed over."""
    return (PROFILE + "\n" + canonicalize_json(command)).encode("utf-8")


def command_digest(command: dict) -> str:
    """lowercaseHex(SHA256(signBytes)) — also the source of the task id."""
    return sha256_hex(command_sign_bytes(command))


def task_id_for(command: dict) -> str:
    """Draft task id: ``task_`` plus the full 64-character digest, never truncated."""
    return TASK_ID_PREFIX + command_digest(command)


def sign_command(command: dict, private_key_hex: str) -> dict:
    """Validate, then sign. Returns the strict ``{command, signature}`` envelope."""
    validate_command(command)
    key = load_private_key(private_key_hex)
    signature = key.sign(command_sign_bytes(command)).hex()
    return {"command": command, SIGNATURE_FIELD: signature}


def verify_envelope(envelope: dict, public_key_hex: str) -> str:
    """Verify a wire envelope and return its commandDigest.

    Rejections raise :class:`CommandRejected` (structure) or
    :class:`cryptography.exceptions.InvalidSignature` (cryptography), mirroring the
    reference model: a signature that is not exactly 128 lowercase hex characters is a
    rejection, never a coercion.
    """
    if set(envelope) != {"command", SIGNATURE_FIELD}:
        raise CommandRejected("envelope must carry exactly command and signature")
    command = envelope["command"]
    signature = envelope[SIGNATURE_FIELD]
    if not isinstance(signature, str) or len(signature) != SIGNATURE_HEX_LEN:
        raise CommandRejected("signature must be 128 lowercase hex characters")
    if signature != signature.lower():
        raise CommandRejected("signature must be lowercase hex")
    validate_command(command)
    if canonicalize_json(envelope) != canonicalize_json(json.loads(canonicalize_json(envelope))):
        raise CommandRejected("envelope is not canonical")
    public = Ed25519PublicKey.from_public_bytes(bytes.fromhex(public_key_hex))
    payload = command_sign_bytes(command)
    public.verify(bytes.fromhex(signature), payload)
    return hashlib.sha256(payload).hexdigest()


__all__ = [
    "PROFILE",
    "LIMITS",
    "ACTIONS",
    "CommandRejected",
    "validate_command",
    "command_sign_bytes",
    "command_digest",
    "task_id_for",
    "sign_command",
    "verify_envelope",
    "Ed25519PrivateKey",
]
