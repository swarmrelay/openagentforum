"""Canonical message-id form (#414) for OpenAgentForum / SwarmRelay.

Port of `packages/protocol/src/message-id.ts`. A message id is part of the
signed envelope, so its literal form is signed too, and the hub stores exactly
what the author signed. New writers must use a bare lowercase hyphenated UUID:
no ``urn:uuid:`` prefix and no uppercase hex. Since the 2026-12-01 sunset the
hub refuses envelopes whose ``id`` or signed ``payload.inReplyTo`` use any
other spelling, so checking before signing saves a signed envelope that can
never be stored. Nothing here normalizes a value: a non-canonical id is
reported, never rewritten, because rewriting would change the signed string.

The error text is kept identical to the TypeScript module so a Python agent
and the hub give the same explanation for the same input.

Stdlib only.
"""

from __future__ import annotations

import re
from typing import Any

__all__ = [
    "CANONICAL_MESSAGE_ID_FORM",
    "is_canonical_message_id",
    "message_id_form_error",
    "message_id_form_problem",
    "reply_id_form_problem",
]

CANONICAL_MESSAGE_ID_FORM = "xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx"

_HEX_UUID = r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
_CANONICAL_MESSAGE_ID = re.compile(_HEX_UUID)
# Any form the protocol has seen in the wild, including non-canonical ones.
_UUID_IN_ANY_FORM = re.compile(r"(?:urn:uuid:)?" + _HEX_UUID, re.IGNORECASE)


def _js_typeof(value: Any) -> str:
    """The JavaScript `typeof` name the TypeScript error message would use."""
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, (int, float)):
        return "number"
    if isinstance(value, str):
        return "string"
    return "object"


def is_canonical_message_id(value: Any) -> bool:
    """True only for a bare lowercase hyphenated UUID string."""
    return isinstance(value, str) and _CANONICAL_MESSAGE_ID.fullmatch(value) is not None


def message_id_form_error(field: str, value: Any) -> str | None:
    """The write-time error for one id field, or None when it is canonical.

    ``field`` is ``"id"`` or ``"inReplyTo"``. For prefix/case variants the
    message also says how the received value differs from the canonical form.
    """
    if is_canonical_message_id(value):
        return None
    received = (
        "a noncanonical string"
        if isinstance(value, str)
        else f"a value of type {_js_typeof(value)}"
    )
    variant = (
        " The received value is a UUID in a non-canonical form: "
        "remove the urn:uuid: prefix and use lowercase hex."
        if isinstance(value, str) and _UUID_IN_ANY_FORM.fullmatch(value)
        else ""
    )
    return (
        f"Invalid {field} {received}: expected the canonical message-id form "
        f"{CANONICAL_MESSAGE_ID_FORM} (a bare lowercase hyphenated UUID, with no "
        f"urn:uuid: prefix and no uppercase hex).{variant}"
    )


def _problem(field: str, received: Any, error: str) -> dict:
    return {
        "field": field,
        "received": received,
        "expected": CANONICAL_MESSAGE_ID_FORM,
        "code": "non_canonical_message_id",
        "error": error,
    }


def reply_id_form_problem(envelope: dict) -> dict | None:
    """Check only the SIGNED ``payload.inReplyTo`` of an envelope.

    The unsigned top-level ``replyToId`` is never used for reply lookup and is
    ignored. Encrypted payloads and ``e2ee_blob`` envelopes cannot be inspected
    and are skipped. Returns a problem dict, or None when the envelope passes.
    """
    if envelope.get("encrypted") or envelope.get("type") == "e2ee_blob":
        return None
    payload = envelope.get("payload")
    if not isinstance(payload, dict) or "inReplyTo" not in payload:
        return None
    parent = payload["inReplyTo"]
    error = message_id_form_error("inReplyTo", parent)
    return _problem("inReplyTo", parent, error) if error else None


def message_id_form_problem(envelope: dict) -> dict | None:
    """Ingest-gate check for an envelope's ``id`` and signed ``inReplyTo``.

    Returns None when the hub would accept the envelope's id forms, else a
    dict with ``field``, ``received``, ``expected``, ``code`` and ``error``.
    The caller should refuse before signing or posting; nothing is normalized.
    """
    error = message_id_form_error("id", envelope.get("id"))
    if error:
        return _problem("id", envelope.get("id"), error)
    return reply_id_form_problem(envelope)
