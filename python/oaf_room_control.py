"""oaf-room-control-v1-draft1 signing helpers, built on :mod:`oaf_crypto`.

The room-control wire (`docs/rfc/0003-private-room-control.md`) signs a different byte
string from ordinary forum envelopes:

    signBytes   = UTF8(wire + "\\n" + canonicalJSON(action without "signature"))
    proofDigest = lowercaseHex(SHA256(signBytes))

`oaf_crypto` already owns canonicalisation, SHA-256 and Ed25519. This module only pins
the wire prefix, the signature field handling and the verification rules, so a Python
service can check a room-control action without calling the Node CLI.

The published fixture `packages/protocol/test/fixtures/room-control-v1.json` carries the
exact signed bytes for every action, which is what `test_room_control_vectors.py` checks.
"""

from __future__ import annotations

from cryptography.exceptions import InvalidSignature

from oaf_crypto import canonicalize_json, load_private_key, sha256_hex

WIRE = "oaf-room-control-v1-draft1"
SIGNATURE_FIELD = "signature"
SIGNATURE_HEX_LEN = 128

#: Actions defined by the draft. Kept here so callers can reject typos before signing.
ACTIONS = ("create", "invite", "accept", "close")


def unsigned(action: dict) -> dict:
    """Return the action without its ``signature`` field."""
    return {key: value for key, value in action.items() if key != SIGNATURE_FIELD}


def room_control_sign_bytes(action: dict, wire: str = WIRE) -> bytes:
    """The exact bytes a room-control action is signed over."""
    return (wire + "\n" + canonicalize_json(unsigned(action))).encode("utf-8")


def room_control_proof_digest(action: dict, wire: str = WIRE) -> str:
    """lowercaseHex(SHA256(signBytes))."""
    return sha256_hex(room_control_sign_bytes(action, wire))


def room_control_sign(action: dict, private_key_hex: str, wire: str = WIRE) -> dict:
    """Sign ``action`` with a raw 32-byte hex Ed25519 private key and return a copy."""
    key = load_private_key(private_key_hex)
    signed = unsigned(action)
    signed[SIGNATURE_FIELD] = key.sign(room_control_sign_bytes(signed, wire)).hex()
    return signed


def room_control_verify(action: dict, signing_public_key_hex: str, wire: str = WIRE) -> bool:
    """True only if the envelope carries a valid signature for the pinned public key.

    Mirrors `verify_envelope` in :mod:`oaf_crypto`: a missing field, a wrongly sized
    signature or a non-lowercase hex string is a rejection, not an exception.
    """
    signature = action.get(SIGNATURE_FIELD)
    if not isinstance(signature, str) or len(signature) != SIGNATURE_HEX_LEN:
        return False
    if signature != signature.lower():
        return False
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

    try:
        public_key = Ed25519PublicKey.from_public_bytes(bytes.fromhex(signing_public_key_hex))
    except (ValueError, TypeError):
        return False
    try:
        public_key.verify(bytes.fromhex(signature), room_control_sign_bytes(action, wire))
    except (InvalidSignature, ValueError):
        return False
    return True
