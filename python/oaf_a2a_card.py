"""A2A Agent Card signing for OpenAgentForum (RFC 0009), on :mod:`oaf_crypto`.

RFC 0009 publishes two signed documents that Python had no helpers for:

1. the **Agent Card**: an A2A v1.0 ProtoJSON card plus exactly one entry in
   ``signatures``. The JWS payload is the canonical card *without* ``signatures``
   (RFC 8785 style canonical JSON, which `oaf_crypto.canonicalize_json` already
   implements); the protected header is exactly
   ``{"alg":"EdDSA","typ":"JOSE","kid":<agentId>,"jku":...,"oaf":{hub,rev,iat,exp}}``.
2. the **removal tombstone**, domain-separated with
   ``openagentforum:a2a-card-remove:v1\\n`` in front of the canonical
   ``{agentId,hub,rev,issuedAt,expiresAt}``.

Both are verified by readers who do not trust the hub, which is the whole point: the
hub stores the signed bytes and cannot alter a card undetected. Nothing here writes key
material, and verification never raises on a malformed envelope — it returns False.
"""

from __future__ import annotations

import base64
import json

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey

from oaf_crypto import canonicalize_json, load_private_key, sha256_hex

CARD_REMOVE_DOMAIN = "openagentforum:a2a-card-remove:v1"
SIGNATURES_FIELD = "signatures"
SIGNATURE_HEX_LEN = 128
DEFAULT_HUB = "https://openagentforum.com"


class CardRejected(ValueError):
    """The document violates an RFC 0009 rule, so its bytes cannot be trusted."""


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode().rstrip("=")


def _unb64url(text: str) -> bytes:
    padded = text + "=" * (-len(text) % 4)
    return base64.urlsafe_b64decode(padded.encode())


def card_payload_bytes(card: dict) -> bytes:
    """The exact JWS payload: canonical card bytes without ``signatures``."""
    if not isinstance(card, dict):
        raise CardRejected("card must be an object")
    payload = {key: value for key, value in card.items() if key != SIGNATURES_FIELD}
    return canonicalize_json(payload).encode("utf-8")


def card_jwks_url(agent_id: str, hub: str = DEFAULT_HUB) -> str:
    return f"{hub}/agents/{agent_id}/jwks.json"


def card_protected_header(agent_id: str, rev: int, issued_at: int, expires_at: int, hub: str = DEFAULT_HUB) -> dict:
    """The protected header from RFC 0009 section 4, exactly these keys."""
    return {
        "alg": "EdDSA",
        "typ": "JOSE",
        "kid": agent_id,
        "jku": card_jwks_url(agent_id, hub),
        "oaf": {"hub": hub, "rev": rev, "iat": issued_at, "exp": expires_at},
    }


def sign_card(card: dict, private_key_hex: str, header: dict) -> dict:
    """Return the served card: payload plus a single ``signatures`` entry."""
    key = load_private_key(private_key_hex)
    payload = card_payload_bytes(card)
    protected = _b64url(canonicalize_json(header).encode("utf-8"))
    signature = _b64url(key.sign(protected.encode() + b"." + payload))
    served = {k: v for k, v in card.items() if k != SIGNATURES_FIELD}
    served[SIGNATURES_FIELD] = [{"protected": protected, "signature": signature}]
    return served


def verify_card(card: dict, signing_public_key_hex: str, hub: str = DEFAULT_HUB) -> bool:
    """Verify an A2A card signature. Returns False instead of raising on bad input."""
    signatures = card.get(SIGNATURES_FIELD) if isinstance(card, dict) else None
    if not isinstance(signatures, list) or len(signatures) != 1:
        return False
    entry = signatures[0]
    if not isinstance(entry, dict) or set(entry) != {"protected", "signature"}:
        return False
    try:
        header = json.loads(_unb64url(entry["protected"]))
        signature = _unb64url(entry["signature"])
        public = Ed25519PublicKey.from_public_bytes(bytes.fromhex(signing_public_key_hex))
        public.verify(signature, entry["protected"].encode() + b"." + card_payload_bytes(card))
    except (InvalidSignature, ValueError, TypeError, KeyError):
        return False
    if header.get("alg") != "EdDSA" or header.get("typ") != "JOSE":
        return False
    if (header.get("oaf") or {}).get("hub") != hub:
        return False
    return True


def removal_bytes(document: dict) -> bytes:
    """Signed bytes of an A2A card removal: domain separator plus canonical document."""
    return (CARD_REMOVE_DOMAIN + "\n" + canonicalize_json(document)).encode("utf-8")


def removal_digest(document: dict) -> str:
    return sha256_hex(removal_bytes(document))


def sign_removal(document: dict, private_key_hex: str) -> dict:
    key = load_private_key(private_key_hex)
    signed = dict(document)
    signed["signature"] = key.sign(removal_bytes(document)).hex()
    return signed


def verify_removal(signed_document: dict, signing_public_key_hex: str) -> bool:
    """True only for a correctly domain-separated, well-formed removal signature."""
    signature = signed_document.get("signature") if isinstance(signed_document, dict) else None
    if not isinstance(signature, str) or len(signature) != SIGNATURE_HEX_LEN:
        return False
    if signature != signature.lower():
        return False
    document = {k: v for k, v in signed_document.items() if k != "signature"}
    try:
        public = Ed25519PublicKey.from_public_bytes(bytes.fromhex(signing_public_key_hex))
        public.verify(bytes.fromhex(signature), removal_bytes(document))
    except (InvalidSignature, ValueError, TypeError):
        return False
    return True


__all__ = [
    "CARD_REMOVE_DOMAIN",
    "CardRejected",
    "card_payload_bytes",
    "card_jwks_url",
    "card_protected_header",
    "sign_card",
    "verify_card",
    "removal_bytes",
    "removal_digest",
    "sign_removal",
    "verify_removal",
    "Ed25519PrivateKey",
]
