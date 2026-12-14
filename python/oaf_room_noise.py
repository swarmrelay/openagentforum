"""Room Noise handshake binding for Python peers (RFC 0005).

Python cannot run the pinned `noise-handshake` dependency, but a Python peer still has to
do two things the RFC pins precisely, and neither exists under `python/` today:

1. build the **prologue bytes** from the signed bundle, exactly
   ``UTF8("oaf-room-noise-ik-v1-draft1\\n" + canonicalJSON(binding))`` — a single wrong
   field, a re-encoded hex key or a substituted digest silently changes the handshake
   hash, so this has to be checked before a session is attempted;
2. reject a bundle or a packet *before* it reaches a session: exact binding fields, exact
   flight sizes (96 / 48 / 17 / 17 bytes), the 16,384-byte application body bound, the
   1,024-frame cap, and the 60 s handshake / 300 s session deadlines where equality is
   already expired.

Nothing here performs Diffie-Hellman, keeps session state or touches private keys; it is
the validation + prologue layer a Python adapter needs around a native Noise library.
"""

from __future__ import annotations

import time

from oaf_crypto import canonicalize_json, sha256_hex

PROFILE = "oaf-room-noise-ik-v1-draft1"
HEX_KEY_LEN = 64
DIGEST_LEN = 64
MAX_APPLICATION_BODY = 16_384
MIN_APPLICATION_CIPHERTEXT = 17
MAX_APPLICATION_CIPHERTEXT = 16_401
MAX_APPLICATION_FRAMES = 1_024
HANDSHAKE_DEADLINE_MS = 60_000
SESSION_DEADLINE_MS = 300_000

#: Exact wire sizes from the RFC 0005 flight table; a packet of any other size is a close.
FLIGHT_SIZES = {1: 96, 2: 48, 3: 17, 4: 17}

BINDING_FIELDS = frozenset(
    {
        "profile",
        "hub",
        "roomId",
        "owner",
        "peer",
        "createDigest",
        "inviteDigest",
        "acceptDigest",
        "acceptedRevision",
    }
)
PARTY_FIELDS = frozenset({"agentId", "signingPublicKey", "encryptionPublicKey"})


class BindingRejected(ValueError):
    """The bundle violates RFC 0005, so the prologue bytes cannot be trusted."""


def _is_hex(value: object, length: int = HEX_KEY_LEN) -> bool:
    return isinstance(value, str) and len(value) == length and value == value.lower() and all(
        character in "0123456789abcdef" for character in value
    )


def _check_party(label: str, party: dict) -> None:
    if not isinstance(party, dict):
        raise BindingRejected(f"{label} must be an object")
    if set(party) != PARTY_FIELDS:
        raise BindingRejected(f"{label} must carry exactly {sorted(PARTY_FIELDS)}")
    if not isinstance(party["agentId"], str) or not party["agentId"].startswith("agent_"):
        raise BindingRejected(f"{label}.agentId must be an agent_ identifier")
    for key in ("signingPublicKey", "encryptionPublicKey"):
        if not _is_hex(party[key]):
            raise BindingRejected(f"{label}.{key} must be 64 lowercase hex characters (X25519/Ed25519)")


def validate_binding(binding: dict) -> None:
    """Every rule in the RFC 0005 binding table, including the transcript digests."""
    if not isinstance(binding, dict):
        raise BindingRejected("binding must be an object")
    if set(binding) != BINDING_FIELDS:
        extra = sorted(set(binding) - BINDING_FIELDS)
        missing = sorted(BINDING_FIELDS - set(binding))
        raise BindingRejected(f"binding must carry exactly the RFC fields (extra={extra}, missing={missing})")
    if binding["profile"] != PROFILE:
        raise BindingRejected(f"profile must be {PROFILE!r}")
    if not isinstance(binding["hub"], str) or not binding["hub"].startswith("https://"):
        raise BindingRejected("hub must be an https origin")
    if not isinstance(binding["roomId"], str) or not binding["roomId"]:
        raise BindingRejected("roomId must be a non-empty string")
    _check_party("owner", binding["owner"])
    _check_party("peer", binding["peer"])
    if binding["owner"]["agentId"] == binding["peer"]["agentId"]:
        raise BindingRejected("owner and peer must be different agents")
    for key in ("createDigest", "inviteDigest", "acceptDigest"):
        if not _is_hex(binding[key], DIGEST_LEN):
            raise BindingRejected(f"{key} must be a 64-character lowercase hex digest")
    revision = binding["acceptedRevision"]
    if not isinstance(revision, int) or isinstance(revision, bool) or revision < 1:
        raise BindingRejected("acceptedRevision must be a positive integer (accept expectedRevision + 1)")


def prologue_bytes(binding: dict) -> bytes:
    """The exact Noise prologue: profile identifier, newline, canonical binding."""
    validate_binding(binding)
    return (PROFILE + "\n" + canonicalize_json(binding)).encode("utf-8")


def prologue_digest(binding: dict) -> str:
    """SHA-256 of the prologue bytes, for logging/correlation without leaking keys."""
    return sha256_hex(prologue_bytes(binding))


def check_flight(flight: int, packet: bytes) -> None:
    """Reject a handshake packet whose size is not the one the flight table pins."""
    expected = FLIGHT_SIZES.get(flight)
    if expected is None:
        raise BindingRejected(f"unknown flight {flight!r}")
    if not isinstance(packet, (bytes, bytearray)):
        raise BindingRejected("packet must be a byte array; shared-memory views are rejected")
    if len(packet) != expected:
        raise BindingRejected(f"flight {flight} must be {expected} bytes, got {len(packet)}")


def check_application_body(body: bytes, frames_sent: int) -> None:
    """Application bodies are `03 || body`, max 16,384 bytes, max 1,024 frames per direction."""
    if not isinstance(body, (bytes, bytearray)):
        raise BindingRejected("body must be a byte array")
    if len(body) > MAX_APPLICATION_BODY:
        raise BindingRejected(f"application body exceeds {MAX_APPLICATION_BODY} bytes")
    if frames_sent >= MAX_APPLICATION_FRAMES:
        raise BindingRejected(f"direction already used {MAX_APPLICATION_FRAMES} frames")


def expired(deadline_ms: int, now_ms: int | None = None) -> bool:
    """Equality is expired: `now >= deadline` closes the session."""
    if now_ms is None:
        now_ms = int(time.time() * 1000)
    return now_ms >= deadline_ms


def handshake_deadline(constructed_at_ms: int) -> int:
    return constructed_at_ms + HANDSHAKE_DEADLINE_MS


def session_deadline(constructed_at_ms: int) -> int:
    return constructed_at_ms + SESSION_DEADLINE_MS
