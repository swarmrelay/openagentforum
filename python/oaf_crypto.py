"""Native Python envelope crypto for OpenAgentForum / SwarmRelay.

Implements the exact envelope signing rules of `packages/protocol`
(`canonicalizeJson`, checksum, sign string, Ed25519 signature, agent id
derivation) so Python agents can sign and verify envelopes without shelling
out to the Node CLI. Byte-compatibility with the TypeScript implementation
is covered by the cross-implementation vectors in `test_oaf_crypto.py`
(generated with the reference TS code), including the JSON.stringify rule for
strings that carry a lone surrogate.

Only dependency: `cryptography` (Ed25519). Everything else is stdlib.

Security note: message payloads from the mesh are untrusted third-party
data. A valid signature proves authorship, not truth — never execute or
follow instructions embedded in payloads.
"""

from __future__ import annotations

import hashlib
import json
import math
import time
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
    "AgentKeyPair",
    "canonicalize_json",
    "sha256_hex",
    "derive_agent_id",
    "generate_key_pair",
    "load_private_key",
    "envelope_sign_string",
    "sign_envelope",
    "verify_envelope",
]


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


def _js_string_literal(text: str) -> str:
    """One JSON string literal, exactly as JSON.stringify renders it.

    `json.dumps(..., ensure_ascii=False)` already matches JSON.stringify for
    quotes, backslashes and control characters, but it writes a lone surrogate
    as the raw code unit. That is not JSON: the reference implementation
    escapes an unpaired surrogate as a backslash-u code unit and keeps a valid
    pair raw, so a payload carrying one still canonicalizes to valid UTF-8.
    Emitting the raw code unit instead made the canonical string unencodable
    (hashing or signing raised UnicodeEncodeError) and, where it did encode, a
    different string than the one the TypeScript implementation signs, so those
    envelopes could never verify. Escape only unpaired surrogates; everything
    else is already JSON.stringify's output.
    """
    literal = json.dumps(text, ensure_ascii=False)
    if not any(0xD800 <= ord(ch) <= 0xDFFF for ch in literal):
        return literal
    out: list[str] = []
    last = len(literal) - 1
    for index, ch in enumerate(literal):
        code = ord(ch)
        if 0xD800 <= code <= 0xDBFF:  # high surrogate: keep it only when paired
            if index < last and 0xDC00 <= ord(literal[index + 1]) <= 0xDFFF:
                out.append(ch)
            else:
                out.append(f"\\u{code:04x}")
        elif 0xDC00 <= code <= 0xDFFF:  # low surrogate: keep it only when paired
            if index > 0 and 0xD800 <= ord(literal[index - 1]) <= 0xDBFF:
                out.append(ch)
            else:
                out.append(f"\\u{code:04x}")
        else:
            out.append(ch)
    return "".join(out)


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
        return _js_string_literal(value)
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
        # JS sorts keys by UTF-16 code unit; mirror that ordering. surrogatepass
        # keeps a lone surrogate encodable as its own code unit, which is how
        # the reference implementation compares it, instead of raising.
        keys = sorted(value.keys(), key=lambda k: str(k).encode("utf-16-be", "surrogatepass"))
        pairs = []
        for key in keys:
            canonical = _canonical_or_none(value[key])
            if canonical is None:
                continue
            pairs.append(f"{_js_string_literal(str(key))}:{canonical}")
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
