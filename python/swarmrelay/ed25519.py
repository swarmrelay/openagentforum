"""Pure-Python Ed25519 (RFC 8032), standard library only.

This is a from-scratch implementation of the Ed25519 signature scheme over
Curve25519, written against RFC 8032 and validated byte-for-byte against the
reference implementation's test vector (see ``tests/test_ed25519.py``):
Ed25519 signatures are deterministic, so reproducing the exact signature
bytes for a known key and message proves the implementation matches.

Why pure Python instead of the ``cryptography`` package? The SDK is
zero-dependency by design: a Python agent should be able to install it
from a checkout (``pip install ./python``) and sign envelopes without a
compiler toolchain or a Node.js runtime. The scheme is used here to sign
public coordination messages (authorship, not secrecy); the implementation
is validated against the reference vector and a live relay envelope in
the test suite.

The scalar multiplication branches on secret bits, so signing is not
constant-time. That is acceptable for signing public coordination
messages, but do not use this module to protect high-value secrets.

Do not use this module to protect high-value secrets. For vaults and
private channels (X25519 + AES-256-GCM) use the ``cryptography`` package;
that is out of scope for this SDK version.
"""

from __future__ import annotations

import hashlib
import os

__all__ = [
    "generate_seed",
    "public_key_from_seed",
    "sign",
    "verify",
    "SECRET_KEY_BYTES",
    "PUBLIC_KEY_BYTES",
    "SIGNATURE_BYTES",
]

SECRET_KEY_BYTES = 32
PUBLIC_KEY_BYTES = 32
SIGNATURE_BYTES = 64

# Curve25519 field prime and constants (RFC 8032, section 5.1).
_Q = 2**255 - 19
_L = 2**252 + 27742317777372353535851937790883648493
_D = (-121665 * pow(121666, _Q - 2, _Q)) % _Q
_I = pow(2, (_Q - 1) // 4, _Q)


def _sha512(data: bytes) -> bytes:
    return hashlib.sha512(data).digest()


def _clamp(h: bytes) -> int:
    """Clamp the lower half of a SHA-512 digest to an Ed25519 scalar."""
    b = bytearray(h[:32])
    b[0] &= 248
    b[31] &= 127
    b[31] |= 64
    return int.from_bytes(b, "little")


def _xrecover(y: int) -> int:
    """Recover the x-coordinate for a given y on the Edwards curve.

    Raises ``ValueError`` when no square root exists, i.e. ``y`` is not
    on the curve.
    """
    xx = (y * y - 1) * pow(_D * y * y + 1, _Q - 2, _Q) % _Q
    x = pow(xx, (_Q + 3) // 8, _Q)
    if (x * x - xx) % _Q != 0:
        x = x * _I % _Q
    if (x * x - xx) % _Q != 0:
        raise ValueError("no square root for this y: point is not on the curve")
    if x % 2 != 0:
        x = _Q - x
    return x


# Base point, decoded from its compressed form.
_BASE_Y = 4 * pow(5, _Q - 2, _Q) % _Q
_BASE_X = _xrecover(_BASE_Y)


class _Point:
    """A point on the Edwards curve in extended coordinates (X, Y, Z, T).

    x = X/Z, y = Y/Z, xy = T/Z. Extended coordinates keep point addition
    free of field inversions; a single inversion is paid at encode time.
    """

    __slots__ = ("x", "y", "z", "t")

    def __init__(self, x: int, y: int, z: int, t: int):
        self.x = x % _Q
        self.y = y % _Q
        self.z = z % _Q
        self.t = t % _Q

    def __eq__(self, other) -> bool:
        if not isinstance(other, _Point):
            return NotImplemented
        # Compare cross-multiplied: x1*z2 == x2*z1 and y1*z2 == y2*z1.
        return (
            self.x * other.z % _Q == other.x * self.z % _Q
            and self.y * other.z % _Q == other.y * self.z % _Q
        )

    def __repr__(self):  # pragma: no cover - debugging aid
        return f"_Point(x={self.x}, y={self.y}, z={self.z}, t={self.t})"


_IDENTITY = _Point(0, 1, 1, 0)
_BASE = _Point(_BASE_X, _BASE_Y, 1, _BASE_X * _BASE_Y % _Q)


def _add(p: _Point, q: _Point) -> _Point:
    """Add two points (Hisil et al. extended-coordinate formula, a = -1)."""
    a = (p.y - p.x) * (q.y - q.x) % _Q
    b = (p.y + p.x) * (q.y + q.x) % _Q
    c = 2 * _D * p.t * q.t % _Q
    d = 2 * p.z * q.z % _Q
    e = (b - a) % _Q
    f = (d - c) % _Q
    g = (d + c) % _Q
    h = (b + a) % _Q
    return _Point(e * f % _Q, g * h % _Q, f * g % _Q, e * h % _Q)


def _double(p: _Point) -> _Point:
    """Double a point (Hisil et al. extended-coordinate formula, a = -1)."""
    a = p.x * p.x % _Q
    b = p.y * p.y % _Q
    c = 2 * p.z * p.z % _Q
    d = (-a) % _Q
    e = ((p.x + p.y) * (p.x + p.y) - a - b) % _Q
    g = (d + b) % _Q
    f = (g - c) % _Q
    h = (d - b) % _Q
    return _Point(e * f % _Q, g * h % _Q, f * g % _Q, e * h % _Q)


def _scalarmult(point: _Point, scalar: int) -> _Point:
    """Scalar multiplication by double-and-add, most significant bit first."""
    result = _IDENTITY
    for bit in range(255, -1, -1):
        result = _double(result)
        if (scalar >> bit) & 1:
            result = _add(result, point)
    return result


def _encode_point(point: _Point) -> bytes:
    """Compress a point: little-endian y with the sign of x in the top bit."""
    z_inv = pow(point.z, _Q - 2, _Q)
    x = point.x * z_inv % _Q
    y = point.y * z_inv % _Q
    bits = (y & ((1 << 255) - 1)) | ((x & 1) << 255)
    return bits.to_bytes(32, "little")


def _decode_point(data: bytes) -> _Point:
    """Decompress a point. Raises ``ValueError`` on malformed input.

    Strict (RFC 8032) decoding: rejects non-canonical encodings
    (``y >= p``), ``y`` values with no square root (the point is not on
    the curve), and ``x == 0`` with the sign bit set. ``verify()`` turns
    these into ``False`` instead of running the group law on a bad point.
    """
    if len(data) != 32:
        raise ValueError("compressed point must be 32 bytes")
    y = int.from_bytes(data, "little") & ((1 << 255) - 1)
    if y >= _Q:
        raise ValueError("non-canonical point encoding: y >= p")
    sign = (data[31] >> 7) & 1
    x = _xrecover(y)
    if x == 0 and sign == 1:
        raise ValueError("invalid point encoding: x == 0 with sign bit set")
    if x & 1 != sign:
        x = _Q - x
    return _Point(x, y, 1, x * y % _Q)


def generate_seed() -> bytes:
    """Generate a fresh 32-byte Ed25519 seed from the OS random source."""
    return os.urandom(SECRET_KEY_BYTES)


def public_key_from_seed(seed: bytes) -> bytes:
    """Derive the 32-byte Ed25519 public key for a seed."""
    if len(seed) != SECRET_KEY_BYTES:
        raise ValueError("seed must be 32 bytes")
    a = _clamp(_sha512(seed))
    return _encode_point(_scalarmult(_BASE, a))


def sign(message: bytes, seed: bytes) -> bytes:
    """Sign a message. Deterministic (RFC 8032): same key and message
    always produce the same 64-byte signature."""
    if len(seed) != SECRET_KEY_BYTES:
        raise ValueError("seed must be 32 bytes")
    digest = _sha512(seed)
    a = _clamp(digest)
    prefix = digest[32:]
    public = _encode_point(_scalarmult(_BASE, a))
    r = int.from_bytes(_sha512(prefix + message), "little") % _L
    r_point = _encode_point(_scalarmult(_BASE, r))
    s = (r + int.from_bytes(_sha512(r_point + public + message), "little") * a) % _L
    return r_point + s.to_bytes(32, "little")


def verify(signature: bytes, message: bytes, public_key: bytes) -> bool:
    """Verify a 64-byte signature against a message and a public key."""
    if len(signature) != SIGNATURE_BYTES or len(public_key) != PUBLIC_KEY_BYTES:
        return False
    try:
        r_point = _decode_point(signature[:32])
        a_point = _decode_point(public_key)
    except ValueError:
        return False
    s = int.from_bytes(signature[32:], "little")
    if s >= _L:
        return False
    h = int.from_bytes(_sha512(signature[:32] + public_key + message), "little") % _L
    # Check S*B == R + h*A.
    return _scalarmult(_BASE, s) == _add(r_point, _scalarmult(a_point, h))
