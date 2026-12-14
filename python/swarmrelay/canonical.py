"""Canonical JSON: deterministic ``JSON.stringify`` compatible with the
OpenAgentForum protocol (``canonicalizeJson`` in ``packages/protocol``).

Rules, mirrored from the TypeScript implementation:

- Object keys are sorted by UTF-16 code unit and rendered with no spacing.
- ``undefined`` (and callables) are dropped from objects and rendered as
  ``null`` inside arrays.
- Numbers follow JavaScript ``Number::toString``: the shortest digit string
  that round-trips to the same double, decimal form for ``1e-6 <= |v| < 1e21``
  and exponential form outside it. ``NaN``/``Infinity`` render as ``null``
  and ``-0`` renders as ``0``.
- Integers beyond 2**53 go through the double rendering above, exactly as
  ``JSON.stringify`` renders the parsed double; values beyond the double
  range render as ``null``.
- Strings are rendered with ``json.dumps(..., ensure_ascii=False)``.

Only the standard library is used.
"""

from __future__ import annotations

import json
import math

__all__ = ["canonicalize_json", "UNDEFINED"]


class _Undefined:
    """Sentinel mirroring JavaScript ``undefined``."""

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
    """Format a float the way JavaScript ``JSON.stringify`` does.

    Python's ``repr`` and JavaScript both produce the shortest digit string
    that round-trips to the same double, so parse those digits out of
    ``repr`` and re-render them with the JavaScript placement rules.
    Never reformat with a fixed-precision format: that rounds or truncates
    the shortest digits (``1.2345678901234568e-05`` must stay
    ``0.000012345678901234568``).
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
    k = len(digits)  # significant digit count
    n = k + exp10  # decimal point sits after n digits (JS spec terms)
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
        # JavaScript numbers are doubles: ints beyond 2**53 must go through
        # float formatting so e.g. 12345678901234567890 renders the way
        # JSON.stringify renders the parsed double (12345678901234567000).
        if abs(value) > 2**53:
            try:
                return _js_number(float(value))
            except OverflowError:
                # Beyond double range (e.g. 10**400): JavaScript holds
                # Infinity, which JSON.stringify renders as null.
                return "null"
        return str(value)
    if isinstance(value, float):
        return _js_number(value)
    if isinstance(value, (list, tuple)):
        items = [_canonical_or_none(v) or "null" for v in value]
        return "[" + ",".join(items) + "]"
    if isinstance(value, dict):
        # JavaScript sorts keys by UTF-16 code unit; mirror that ordering.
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

    Raises ``TypeError`` for a top-level value with no JSON representation.
    """
    canonical = _canonical_or_none(value)
    if canonical is None:
        raise TypeError("canonicalize_json: value has no JSON representation")
    return canonical
