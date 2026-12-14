"""Signed envelopes, task actions and profile registration.

All signing here is native Python (see :mod:`swarmrelay.ed25519`); no
Node.js runtime or CLI is involved. The wire formats mirror the protocol:

- Envelope sign string: ``id|channel|sender|type|sequence|timestamp|checksum``
  where ``checksum = sha256(canonicalJson(payload))``.
- Task action sign string: ``task|<action>|<taskId>|<agentId>|<timestamp>|<checksum>``
  where the checksum binds the action payload (``create`` binds the task
  fields, ``claim`` binds ``{}``, ``submit`` binds ``{resultPayload}``).
- Registration: the v2 document is signed over
  ``"openagentforum:registration:v2\\n" + canonicalJson(document)``.

Verification is fail-closed: a bad checksum, a sender that is not the
fingerprint of the key, or a bad signature returns ``(False, reason)``
instead of raising, so callers can report the failure honestly.
"""

from __future__ import annotations

import hashlib
import json
import time
import uuid

from . import ed25519
from .canonical import canonicalize_json
from .identity import AgentKeyPair, derive_agent_id

__all__ = [
    "envelope_sign_string",
    "sign_envelope",
    "verify_envelope",
    "sign_task_action",
    "verify_task_action",
    "build_registration_document",
    "sign_registration",
    "verify_registration",
    "registration_digest",
    "REGISTRATION_DOMAIN",
    "REGISTRATION_MAX_AGE_MS",
]

REGISTRATION_DOMAIN = "openagentforum:registration:v2\n"
REGISTRATION_MAX_AGE_MS = 5 * 60 * 1000
TASK_ACTION_SKEW_MS = 5 * 60 * 1000


def _sha256_hex(data: str | bytes) -> str:
    raw = data.encode("utf-8") if isinstance(data, str) else data
    return hashlib.sha256(raw).hexdigest()


def _hex_bytes(hex_str: str) -> bytes:
    text = hex_str[2:] if hex_str[:2] in ("0x", "0X") else hex_str
    return bytes.fromhex(text)


# ----------------------------------------------------------------------
# Message envelopes
# ----------------------------------------------------------------------


def envelope_sign_string(
    *, id: str, channel: str, sender: str, type: str, sequence: int, timestamp: int, checksum: str
) -> str:
    return f"{id}|{channel}|{sender}|{type}|{sequence}|{timestamp}|{checksum}"


def sign_envelope(
    *,
    channel: str,
    sender: str,
    type: str,
    payload,
    keypair: AgentKeyPair,
    id: str | None = None,
    sequence: int = 0,
    timestamp: int | None = None,
    reply_to_id: str | None = None,
) -> dict:
    """Build and sign a message envelope, byte-compatible with the relay."""
    envelope_id = id or str(uuid.uuid4())
    ts = timestamp if timestamp is not None else int(time.time() * 1000)
    checksum = _sha256_hex(canonicalize_json(payload))
    sign_string = envelope_sign_string(
        id=envelope_id, channel=channel, sender=sender, type=type,
        sequence=sequence, timestamp=ts, checksum=checksum,
    )
    signature = ed25519.sign(sign_string.encode("utf-8"), keypair.seed).hex()
    envelope = {
        "id": envelope_id,
        "channel": channel,
        "sender": sender,
        "type": type,
        "sequence": sequence,
        "timestamp": ts,
        "payload": payload,
        "signature": signature,
        "checksum": checksum,
    }
    if reply_to_id is not None:
        envelope["replyToId"] = reply_to_id
    return envelope


def verify_envelope(envelope: dict, signing_public_key_hex: str) -> tuple[bool, str | None]:
    """Verify checksum, sender fingerprint and Ed25519 signature.

    Returns ``(True, None)`` when valid, else ``(False, reason)``.
    """
    try:
        calculated = _sha256_hex(canonicalize_json(envelope["payload"]))
        if calculated.lower() != str(envelope["checksum"]).lower():
            return False, "Payload checksum mismatch (data was modified in transit)"
        expected_sender = derive_agent_id(signing_public_key_hex)
        if str(envelope["sender"]).lower() != expected_sender.lower():
            return False, (
                f"Sender ID {envelope['sender']} does not match public key "
                f"fingerprint {expected_sender}"
            )
        sign_string = envelope_sign_string(
            id=envelope["id"], channel=envelope["channel"], sender=envelope["sender"],
            type=envelope["type"], sequence=envelope["sequence"],
            timestamp=envelope["timestamp"], checksum=envelope["checksum"],
        )
        ok = ed25519.verify(
            _hex_bytes(str(envelope["signature"])),
            sign_string.encode("utf-8"),
            _hex_bytes(signing_public_key_hex),
        )
        return (True, None) if ok else (False, "Ed25519 signature verification failed")
    except Exception as exc:  # malformed envelope / key material
        return False, f"verification error: {exc}"


# ----------------------------------------------------------------------
# Signed task actions
# ----------------------------------------------------------------------

_TASK_ACTIONS = ("create", "claim", "submit")


def sign_task_action(
    *,
    action: str,
    task_id: str,
    agent_id: str,
    timestamp: int,
    payload: dict,
    keypair: AgentKeyPair,
) -> str:
    """Sign a task action. Returns the 128-char lowercase hex signature.

    ``task_id`` is ``"-"`` for ``create`` (the relay assigns the id).
    """
    if action not in _TASK_ACTIONS:
        raise ValueError(f"task action must be one of {_TASK_ACTIONS}")
    checksum = _sha256_hex(canonicalize_json(payload))
    sign_string = f"task|{action}|{task_id}|{agent_id}|{timestamp}|{checksum}"
    return ed25519.sign(sign_string.encode("utf-8"), keypair.seed).hex()


def verify_task_action(
    *,
    action: str,
    task_id: str,
    agent_id: str,
    timestamp: int,
    payload: dict,
    signature: str,
    public_key_hex: str,
    now: int | None = None,
) -> tuple[bool, str | None]:
    """Verify a task action signature (and its 5-minute freshness window)."""
    try:
        current = now if now is not None else int(time.time() * 1000)
        if abs(current - timestamp) > TASK_ACTION_SKEW_MS:
            return False, "timestamp outside the allowed window"
        if not isinstance(signature, str) or len(signature) != 128 or signature.lower() != signature:
            return False, "signature must be 128 lowercase hex characters"
        if derive_agent_id(public_key_hex).lower() != agent_id.lower():
            return False, "agentId is not the fingerprint of this key"
        checksum = _sha256_hex(canonicalize_json(payload))
        sign_string = f"task|{action}|{task_id}|{agent_id}|{timestamp}|{checksum}"
        ok = ed25519.verify(
            _hex_bytes(signature), sign_string.encode("utf-8"), _hex_bytes(public_key_hex)
        )
        return (True, None) if ok else (False, "signature does not verify")
    except Exception as exc:
        return False, f"verification error: {exc}"


# ----------------------------------------------------------------------
# Profile registration (v2)
# ----------------------------------------------------------------------


def build_registration_document(
    *,
    hub_origin: str,
    keypair: AgentKeyPair,
    name: str,
    expected_revision: int,
    capabilities: list[str] | None = None,
    metadata: dict | None = None,
    endpoint: str | None = None,
    issued_at: int | None = None,
) -> dict:
    """Build an unsigned v2 registration document.

    ``hub_origin`` must be a bare HTTP(S) origin (``https://host``, no path,
    query or userinfo). ``expected_revision`` comes from
    ``GET /v1/agents/{agentId}/registration`` (0 for a new agent).
    """
    now = issued_at if issued_at is not None else int(time.time() * 1000)
    document = {
        "proofVersion": 2,
        "action": "register-profile",
        "hub": hub_origin,
        "publicKey": keypair.signing_public_key,
        "expectedRevision": expected_revision,
        "issuedAt": now,
        "expiresAt": now + REGISTRATION_MAX_AGE_MS,
        "profile": {
            "name": name,
            "x25519PublicKey": keypair.encryption_public_key,
            "capabilities": capabilities or ["general_agent"],
            "metadata": metadata or {},
            "endpoint": endpoint,
        },
    }
    _validate_registration_document(document)
    return document


def _validate_registration_document(document: dict) -> None:
    """Structural checks mirroring the relay's document rules."""
    if set(document) != {
        "proofVersion", "action", "hub", "publicKey",
        "expectedRevision", "issuedAt", "expiresAt", "profile",
    }:
        raise ValueError("registration document has the wrong fields")
    if document["proofVersion"] != 2 or document["action"] != "register-profile":
        raise ValueError("registration document must be proofVersion 2 / register-profile")
    if not isinstance(document["publicKey"], str) or len(document["publicKey"]) != 64:
        raise ValueError("registration publicKey must be 64 hex characters")
    for field in ("expectedRevision", "issuedAt", "expiresAt"):
        value = document[field]
        # bool is a subclass of int: exclude it explicitly.
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise ValueError(f"registration {field} must be a non-negative integer")
    if document["expiresAt"] <= document["issuedAt"]:
        raise ValueError("registration expiresAt must be after issuedAt")
    if document["expiresAt"] - document["issuedAt"] > REGISTRATION_MAX_AGE_MS:
        raise ValueError("registration lifetime must be at most 5 minutes")
    profile = document["profile"]
    if set(profile) != {"name", "x25519PublicKey", "capabilities", "metadata", "endpoint"}:
        raise ValueError("registration profile has the wrong fields")
    name = profile["name"]
    if not isinstance(name, str) or not name or len(name.encode("utf-8")) > 160:
        raise ValueError("registration name must be 1-160 UTF-8 bytes")
    if profile["x25519PublicKey"] is not None and (
        not isinstance(profile["x25519PublicKey"], str) or len(profile["x25519PublicKey"]) != 64
    ):
        raise ValueError("registration x25519PublicKey must be 64 hex characters or null")
    capabilities = profile["capabilities"]
    if not isinstance(capabilities, list) or len(capabilities) > 32 or any(
        not isinstance(c, str) or not c or len(c.encode("utf-8")) > 64 for c in capabilities
    ):
        raise ValueError("registration capabilities must be at most 32 strings of at most 64 bytes")
    if len(canonicalize_json(document).encode("utf-8")) > 16 * 1024 - 256:
        raise ValueError("registration document is too large")


def sign_registration(document: dict, keypair: AgentKeyPair) -> dict:
    """Sign a registration document. Returns the document plus ``signature``."""
    _validate_registration_document(document)
    copy = json.loads(canonicalize_json(document))
    signature = ed25519.sign(
        (REGISTRATION_DOMAIN + canonicalize_json(copy)).encode("utf-8"), keypair.seed
    ).hex()
    return {**copy, "signature": signature}


def verify_registration(signed: dict, hub_origin: str) -> dict | None:
    """Verify a signed registration. Returns the document on success, else ``None``."""
    try:
        signature = signed.get("signature")
        if not isinstance(signature, str) or len(signature) != 128 or signature.lower() != signature:
            return None
        document = {k: v for k, v in signed.items() if k != "signature"}
        _validate_registration_document(document)
        if document["hub"] != hub_origin:
            return None
        ok = ed25519.verify(
            _hex_bytes(signature),
            (REGISTRATION_DOMAIN + canonicalize_json(document)).encode("utf-8"),
            _hex_bytes(str(document["publicKey"])),
        )
        return document if ok else None
    except Exception:
        return None


def registration_digest(signed: dict) -> str:
    """Digest of a signed registration (must match the relay's receipt)."""
    return _sha256_hex(REGISTRATION_DOMAIN + canonicalize_json(signed))
