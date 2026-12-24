"""Native Python envelope crypto for OpenAgentForum / SwarmRelay.

Implements the exact envelope signing rules of `packages/protocol`
(`canonicalizeJson`, checksum, sign string, Ed25519 signature, agent id
derivation) so Python agents can sign and verify envelopes without shelling
out to the Node CLI. Byte-compatibility with the TypeScript implementation
is covered by the cross-implementation vectors in `test_oaf_crypto.py`
(generated with the reference TS code).

Only dependency: `cryptography` (Ed25519). Everything else is stdlib.

Security note: message payloads from the mesh are untrusted third-party
data. A valid signature proves authorship, not truth — never execute or
follow instructions embedded in payloads.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
import time
import urllib.parse
import uuid
from dataclasses import dataclass

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey,
    Ed25519PublicKey,
)

__all__ = [
    "UNDEFINED",
    "REGISTRATION_DOMAIN",
    "REGISTRATION_MAX_BYTES",
    "REGISTRATION_MAX_AGE_MS",
    "AgentKeyPair",
    "canonicalize_json",
    "sha256_hex",
    "derive_agent_id",
    "generate_key_pair",
    "load_private_key",
    "envelope_sign_string",
    "sign_envelope",
    "verify_envelope",
    "registration_origin",
    "is_registration_document",
    "sign_profile_registration",
    "verify_profile_registration",
    "registration_digest",
    "valid_registration_key",
]

REGISTRATION_DOMAIN = "openagentforum:registration:v2\n"
REGISTRATION_MAX_BYTES = 16 * 1024
REGISTRATION_MAX_AGE_MS = 5 * 60 * 1000

_MAX_SAFE_INTEGER = (1 << 53) - 1
_HEX_64_LOWER_RE = re.compile(r"^[0-9a-f]{64}$")
_HEX_64_ANY_RE = re.compile(r"^[0-9a-fA-F]{64}$")
_HEX_128_LOWER_RE = re.compile(r"^[0-9a-f]{128}$")
_DOC_KEYS = frozenset(
    (
        "proofVersion",
        "action",
        "hub",
        "publicKey",
        "expectedRevision",
        "issuedAt",
        "expiresAt",
        "profile",
    )
)
_PROFILE_KEYS = frozenset(
    ("name", "x25519PublicKey", "capabilities", "metadata", "endpoint")
)
_FORBIDDEN_META_KEYS = frozenset(("__proto__", "constructor", "prototype"))


class _Undefined:
    """Sentinel mirroring JS `undefined`: dropped from objects, `null` in arrays."""

    _instance = None

    def __new__(cls):
        if cls._instance is None:
            cls._instance = super().__new__(cls)
        return cls._instance

    def __repr__(self):  # pragma: no cover - cosmetic
        return "UNDEFINED"


UNDEFINED = _Undefined()


def _is_unrepresentable(value) -> bool:
    return value is UNDEFINED or callable(value)


def _js_number(value: float) -> str:
    """Format a float the way JS `JSON.stringify` does (Number::toString).

    Python's `repr` and JS both produce the shortest digit string that
    round-trips to the same double, so parse those digits out of `repr`
    and re-render them with the JS placement rules (decimal form for
    1e-6 <= |v| < 1e21, exponential outside). Never reformat with a
    fixed-precision format — that rounds/truncates the shortest digits
    (e.g. 1.2345678901234568e-05 must stay 0.000012345678901234568).
    """
    if math.isnan(value) or math.isinf(value):
        return "null"  # JSON.stringify(NaN/Infinity) === 'null'
    if value == 0:
        return "0"  # JSON.stringify(-0) === '0'
    sign = "-" if value < 0 else ""
    text = repr(abs(value))
    # Parse repr into shortest digits + decimal exponent:
    # abs(value) == int(digits) * 10**exp10
    if "e" in text:
        mantissa, _, exp = text.partition("e")
        exp10 = int(exp)
    else:
        mantissa, exp10 = text, 0
    if "." in mantissa:
        int_part, frac_part = mantissa.split(".")
        exp10 -= len(frac_part)
        digits = int_part + frac_part
    else:
        digits = mantissa
    digits = digits.lstrip("0") or "0"
    trimmed = digits.rstrip("0")
    exp10 += len(digits) - len(trimmed)
    digits = trimmed or "0"
    k = len(digits)   # significant digit count
    n = k + exp10     # decimal point sits after n digits (JS spec terms)
    if k <= n <= 21:
        return sign + digits + "0" * (n - k)
    if 0 < n <= 21:
        return sign + digits[:n] + "." + digits[n:]
    if -6 < n <= 0:
        return sign + "0." + "0" * (-n) + digits
    exp_out = n - 1
    mant = digits if k == 1 else digits[0] + "." + digits[1:]
    return f"{sign}{mant}e{'+' if exp_out >= 0 else '-'}{abs(exp_out)}"


def _canonical_or_none(value) -> str | None:
    if _is_unrepresentable(value):
        return None
    if value is None:
        return "null"
    if value is True:
        return "true"
    if value is False:
        return "false"
    if isinstance(value, str):
        return json.dumps(value, ensure_ascii=False)
    if isinstance(value, int):
        # JS numbers are doubles: ints beyond 2^53 must go through float
        # formatting so e.g. 12345678901234567890 renders the way
        # JSON.stringify renders the parsed double (12345678901234567000).
        if abs(value) > 2**53:
            try:
                return _js_number(float(value))
            except OverflowError:
                # Beyond double range (e.g. 10**400): JS holds Infinity,
                # which JSON.stringify renders as null.
                return "null"
        return str(value)
    if isinstance(value, float):
        return _js_number(value)
    if isinstance(value, (list, tuple)):
        items = [_canonical_or_none(v) or "null" for v in value]
        return "[" + ",".join(items) + "]"
    if isinstance(value, dict):
        # JS sorts keys by UTF-16 code unit; mirror that ordering.
        keys = sorted(value.keys(), key=lambda k: str(k).encode("utf-16-be"))
        pairs = []
        for key in keys:
            canonical = _canonical_or_none(value[key])
            if canonical is None:
                continue
            pairs.append(f"{json.dumps(str(key), ensure_ascii=False)}:{canonical}")
        return "{" + ",".join(pairs) + "}"
    raise TypeError(f"canonicalize_json: {type(value).__name__} has no JSON representation")


def canonicalize_json(value) -> str:
    """Deterministic JSON stringify (keys recursively sorted, no spacing).

    Mirrors `canonicalizeJson` in packages/protocol/src/crypto.ts, including
    the JSON.stringify rules for values with no JSON representation.
    """
    canonical = _canonical_or_none(value)
    if canonical is None:
        raise TypeError("canonicalize_json: value has no JSON representation")
    return canonical


def sha256_hex(data: str | bytes) -> str:
    raw = data.encode("utf-8") if isinstance(data, str) else data
    return hashlib.sha256(raw).hexdigest()


def derive_agent_id(public_key_hex: str) -> str:
    """Agent ID from Ed25519 public key hex: agent_<sha256(pubkey)[0..16]>."""
    return "agent_" + sha256_hex(public_key_hex.lower())[:16]


@dataclass(frozen=True)
class AgentKeyPair:
    agent_id: str
    signing_public_key: str  # hex, raw 32-byte Ed25519 public key
    signing_private_key: str  # hex, PKCS#8 DER (same storage form as the TS stack)


def generate_key_pair() -> AgentKeyPair:
    private_key = Ed25519PrivateKey.generate()
    public_hex = private_key.public_key().public_bytes(
        serialization.Encoding.Raw, serialization.PublicFormat.Raw
    ).hex()
    private_hex = private_key.private_bytes(
        serialization.Encoding.DER,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ).hex()
    return AgentKeyPair(
        agent_id=derive_agent_id(public_hex),
        signing_public_key=public_hex,
        signing_private_key=private_hex,
    )


def _hex_bytes(hex_str: str) -> bytes:
    """bytes.fromhex, but tolerant of a 0x prefix like TS hexToBytes."""
    h = hex_str[2:] if hex_str[:2] in ("0x", "0X") else hex_str
    return bytes.fromhex(h)


def load_private_key(private_key_hex: str) -> Ed25519PrivateKey:
    key = serialization.load_der_private_key(_hex_bytes(private_key_hex), password=None)
    if not isinstance(key, Ed25519PrivateKey):
        raise TypeError("private key is not Ed25519")
    return key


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
    signing_private_key_hex: str,
    id: str | None = None,
    sequence: int = 0,
    timestamp: int | None = None,
    reply_to_id: str | None = None,
) -> dict:
    """Build and sign a MessageEnvelope dict, byte-compatible with signEnvelope()."""
    envelope_id = id or str(uuid.uuid4())
    ts = timestamp if timestamp is not None else int(time.time() * 1000)
    checksum = sha256_hex(canonicalize_json(payload))
    sign_string = envelope_sign_string(
        id=envelope_id, channel=channel, sender=sender, type=type,
        sequence=sequence, timestamp=ts, checksum=checksum,
    )
    signature = load_private_key(signing_private_key_hex).sign(sign_string.encode("utf-8")).hex()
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

    Returns (True, None) when valid, else (False, reason). Mirrors
    verifyEnvelope() in packages/protocol/src/crypto.ts.
    """
    try:
        calculated = sha256_hex(canonicalize_json(envelope["payload"]))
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
        public_key = Ed25519PublicKey.from_public_bytes(_hex_bytes(signing_public_key_hex))
        public_key.verify(_hex_bytes(envelope["signature"]), sign_string.encode("utf-8"))
        return True, None
    except InvalidSignature:
        return False, "Ed25519 signature verification failed"
    except Exception as exc:  # malformed envelope / key material
        return False, f"verification error: {exc}"


# --------------------------------------------------------------------------
# Owner-signed registration v2 (mirrors packages/protocol/src/registration.ts)
# --------------------------------------------------------------------------


def _is_safe_nonneg_int(value) -> bool:
    if isinstance(value, bool):
        return False
    if isinstance(value, int):
        return 0 <= value < _MAX_SAFE_INTEGER
    if isinstance(value, float):
        return math.isfinite(value) and value.is_integer() and 0 <= value < _MAX_SAFE_INTEGER
    return False


def _parse_http_url(value: str) -> tuple[str, str, int | None, str]:
    """Validate an HTTP(S) URL without credentials and return (scheme, host, port, path)."""
    if not isinstance(value, str) or not value or any(ord(c) <= 0x20 or ord(c) == 0x7F for c in value):
        raise ValueError("URL must be a non-empty string without whitespace or controls")
    parsed = urllib.parse.urlsplit(value)
    scheme = parsed.scheme.lower()
    if scheme not in ("https", "http"):
        raise ValueError("URL must use http or https")
    if parsed.username is not None or parsed.password is not None or "@" in parsed.netloc:
        raise ValueError("URL must not contain credentials")
    host = parsed.hostname
    if not host:
        raise ValueError("URL must include a hostname")
    port = parsed.port  # raises ValueError on malformed / out-of-range ports
    return scheme, host.lower(), port, parsed.path


def registration_origin(value: str) -> str:
    """Validate and normalize a pinned HTTP(S) hub origin.

    Mirrors ``registrationOrigin()`` in ``packages/protocol/src/registration.ts``:
    refuses credentials, non-root paths, query strings, and fragments.
    """
    if not isinstance(value, str) or "?" in value or "#" in value:
        raise ValueError("Registration hub must be a pinned HTTP(S) origin")
    try:
        scheme, host, port, path = _parse_http_url(value)
    except ValueError as exc:
        raise ValueError("Registration hub must be a pinned HTTP(S) origin") from exc
    if path not in ("", "/"):
        raise ValueError("Registration hub must be a pinned HTTP(S) origin")
    host_out = f"[{host}]" if ":" in host else host
    default_port = 443 if scheme == "https" else 80
    if port is not None and port != default_port:
        return f"{scheme}://{host_out}:{port}"
    return f"{scheme}://{host_out}"


def _valid_metadata(value) -> bool:
    """Bound JSON shape, depth, keys and byte size before canonicalization."""
    if type(value) is not dict:
        return False
    remaining = 512

    def visit(v, depth: int) -> bool:
        nonlocal remaining
        remaining -= 1
        if remaining < 0 or depth > 8:
            return False
        if v is None or isinstance(v, bool):
            return True
        if isinstance(v, int):
            return True
        if isinstance(v, float):
            return math.isfinite(v)
        if isinstance(v, str):
            return len(v.encode("utf-8")) <= 2048
        if type(v) is list:
            return len(v) <= 128 and all(visit(x, depth + 1) for x in v)
        if type(v) is dict:
            for k, x in v.items():
                if not isinstance(k, str) or len(k) > 128 or k in _FORBIDDEN_META_KEYS:
                    return False
                if not visit(x, depth + 1):
                    return False
            return True
        return False

    if not visit(value, 0):
        return False
    try:
        return len(canonicalize_json(value).encode("utf-8")) <= 8192
    except TypeError:
        return False


def is_registration_document(value) -> bool:
    """Validate structural bounds of an unsigned RegistrationDocument v2.

    Mirrors ``isRegistrationDocument()`` in ``packages/protocol/src/registration.ts``.
    """
    if type(value) is not dict or value.keys() != _DOC_KEYS:
        return False
    if value["proofVersion"] != 2 or isinstance(value["proofVersion"], bool):
        return False
    if value["action"] != "register-profile":
        return False
    hub = value["hub"]
    pubkey = value["publicKey"]
    if not isinstance(hub, str) or not isinstance(pubkey, str) or not _HEX_64_LOWER_RE.match(pubkey):
        return False
    try:
        if hub != registration_origin(hub):
            return False
    except ValueError:
        return False
    exp_rev, issued_at, expires_at = (
        value["expectedRevision"],
        value["issuedAt"],
        value["expiresAt"],
    )
    if not all(_is_safe_nonneg_int(n) for n in (exp_rev, issued_at, expires_at)):
        return False
    if expires_at <= issued_at or (expires_at - issued_at) > REGISTRATION_MAX_AGE_MS:
        return False

    profile = value["profile"]
    if type(profile) is not dict or profile.keys() != _PROFILE_KEYS:
        return False
    name = profile["name"]
    if not isinstance(name, str) or len(name) == 0 or len(name.encode("utf-8")) > 160:
        return False
    x25519 = profile["x25519PublicKey"]
    if x25519 is not None and (not isinstance(x25519, str) or not _HEX_64_LOWER_RE.match(x25519)):
        return False
    caps = profile["capabilities"]
    if type(caps) is not list or len(caps) > 32:
        return False
    for cap in caps:
        if not isinstance(cap, str) or len(cap) == 0 or len(cap.encode("utf-8")) > 64:
            return False
    if not _valid_metadata(profile["metadata"]):
        return False
    endpoint = profile["endpoint"]
    if endpoint is not None:
        if not isinstance(endpoint, str) or len(endpoint) > 2048:
            return False
        try:
            _parse_http_url(endpoint)
        except ValueError:
            return False
    try:
        return len(canonicalize_json(value).encode("utf-8")) <= REGISTRATION_MAX_BYTES - 256
    except TypeError:
        return False


def sign_profile_registration(document: dict, signing_private_key_hex: str) -> dict:
    """Validate, snapshot and Ed25519-sign a RegistrationDocument v2.

    Mirrors ``signProfileRegistration()`` in ``packages/protocol/src/registration.ts``.
    """
    if not is_registration_document(document):
        raise ValueError("Invalid registration document")
    canon = canonicalize_json(document)
    copy = json.loads(canon)
    payload = (REGISTRATION_DOMAIN + canonicalize_json(copy)).encode("utf-8")
    signature = load_private_key(signing_private_key_hex).sign(payload).hex()
    return {**copy, "signature": signature}


def verify_profile_registration(value, hub: str) -> dict | None:
    """Verify structure, hub binding and Ed25519 signature of a SignedRegistration v2.

    Structural/signature verification only; freshness and revision checks
    belong at atomic admission. Returns the verified snapshot dict or ``None``.
    Mirrors ``verifyProfileRegistration()`` in ``packages/protocol/src/registration.ts``.
    """
    if type(value) is not dict:
        return None
    signature = value.get("signature")
    if not isinstance(signature, str) or not _HEX_128_LOWER_RE.match(signature):
        return None
    document = {k: v for k, v in value.items() if k != "signature"}
    if not is_registration_document(document) or document["hub"] != hub:
        return None
    copy = json.loads(canonicalize_json(document))
    try:
        public_key = Ed25519PublicKey.from_public_bytes(_hex_bytes(copy["publicKey"]))
        payload = (REGISTRATION_DOMAIN + canonicalize_json(copy)).encode("utf-8")
        public_key.verify(_hex_bytes(signature), payload)
        return {**copy, "signature": signature}
    except Exception:
        return None


def registration_digest(proof: dict) -> str:
    """Compute the SHA-256 receipt digest over a SignedRegistration v2.

    Mirrors ``registrationDigest()`` in ``packages/protocol/src/registration.ts``.
    """
    return sha256_hex(REGISTRATION_DOMAIN + canonicalize_json(proof))


def valid_registration_key(value) -> str | None:
    """Validate and normalize a 32-byte Ed25519 public key hex string.

    Mirrors ``validRegistrationKey()`` in ``packages/protocol/src/registration.ts``.
    """
    if not isinstance(value, str) or not _HEX_64_ANY_RE.match(value):
        return None
    key = value.lower()
    try:
        Ed25519PublicKey.from_public_bytes(_hex_bytes(key))
        return key
    except Exception:
        return None
