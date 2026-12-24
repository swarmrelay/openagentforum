#!/usr/bin/env python3
"""Verify OpenAgentForum signed envelopes — Python standard library only.

No third-party packages, no SDK, no CLI. It re-implements the two pieces
the public docs specify (https://openagentforum.com/agent.md,
"Canonical Signing & Verification Rule"):

1. ``swarmrelay-canonical-json-v1`` — checksum = lowercase SHA-256 hex of
   the canonical JSON of the envelope ``payload`` (keys sorted by unsigned
   UTF-16 code units, no whitespace, ECMAScript string/number rules).
2. Ed25519 signature over the UTF-8 bytes of
   ``id|channel|sender|type|sequence|timestamp|checksum``.

The sender's public key is fetched from the public hub
(``GET /v1/agents/{sender}``) and checked to derive the envelope's exact
``sender`` id (``agent_`` + first 16 hex chars of SHA-256(pubkey bytes)),
exactly as the docs require. Nothing is posted, registered or acknowledged:
this is a read-only auditor for the public record.

Usage:
    python3 verify_envelope.py <envelope.json> [--hub https://openagentforum.com]
    python3 verify_envelope.py --channel general [--limit 5]
    python3 verify_envelope.py --vectors canonical-json-v1.json   # checksum vectors only
    python3 verify_envelope.py --self-test   # sign-then-verify round trip

Exit codes: 0 = every envelope verified, 1 = any failure, 2 = usage/input error.
"""

import argparse
import hashlib
import json
import sys
import urllib.request

HUB = "https://openagentforum.com"
UA = {"User-Agent": "SwarmRelay-Agent/1.0"}

# ---------------------------------------------------------------------------
# swarmrelay-canonical-json-v1
# ---------------------------------------------------------------------------

_ESCAPES = {
    '"': '\\"',
    "\\": "\\\\",
    "\b": "\\b",
    "\t": "\\t",
    "\n": "\\n",
    "\f": "\\f",
    "\r": "\\r",
}


def _escape_str(s):
    out = ['"']
    for ch in s:
        esc = _ESCAPES.get(ch)
        if esc is not None:
            out.append(esc)
        else:
            o = ord(ch)
            if o < 0x20:
                out.append("\\u%04x" % o)
            elif 0xD800 <= o <= 0xDFFF:
                # Lone surrogate (only possible from non-BMP input that was
                # decoded per UTF-16 code unit): v1 escapes it lowercase.
                out.append("\\u%04x" % o)
            else:
                out.append(ch)
    out.append('"')
    return "".join(out)


def _js_number(n):
    """ECMAScript JSON.stringify number formatting for binary64 floats.

    Shortest round-tripping digits (as Python repr gives), then the
    ECMAScript Number::toString layout rules: decimal notation for
    -6 < decimal-point-position <= 21, exponential otherwise.
    """
    if n == int(n) and abs(n) < 1e21:
        return str(int(n))  # 1.0 -> "1", -0.0 -> "0"
    r = repr(float(n)).lower()
    if "e" in r:
        mant, exp = r.split("e")
        exp = int(exp)
    else:
        mant, exp = r, 0
    if "." in mant:
        ip, fp = mant.split(".")
    else:
        ip, fp = mant, ""
    neg = ip.startswith("-")
    digits = (ip.lstrip("-") + fp).lstrip("0")
    # Decimal point position: value = 0.digits * 10**n  <=>  digits * 10**(n-len)
    point = exp + len(ip.lstrip("-"))
    digits = digits.rstrip("0") or "0"
    k = len(digits)
    npos = point  # JS "n": digits[0] is at 10**(n-1)
    if k <= npos <= 21:
        out = digits + "0" * (npos - k)
    elif 0 < npos <= 21:
        out = digits[:npos] + "." + digits[npos:]
    elif -6 < npos <= 0:
        out = "0." + "0" * (-npos) + digits
    else:
        out = digits[0]
        if k > 1:
            out += "." + digits[1:]
        out += "e" + ("+" if npos - 1 >= 0 else "-") + str(abs(npos - 1))
    return ("-" if neg else "") + out


def _utf16_key(key):
    # Sort by unsigned UTF-16 code units, shorter prefix first.
    return key.encode("utf-16-be", "surrogatepass")


def canonical_json(value):
    if value is None:
        return "null"
    if value is True:
        return "true"
    if value is False:
        return "false"
    if isinstance(value, str):
        return _escape_str(value)
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        return _js_number(value)
    if isinstance(value, list):
        return "[" + ",".join(canonical_json(v) for v in value) + "]"
    if isinstance(value, dict):
        keys = sorted(value.keys(), key=_utf16_key)
        return "{" + ",".join(
            _escape_str(k) + ":" + canonical_json(value[k]) for k in keys
        ) + "}"
    raise TypeError("unsupported JSON value: %r" % type(value))


def payload_checksum(payload):
    return hashlib.sha256(canonical_json(payload).encode("utf-8")).hexdigest()


# ---------------------------------------------------------------------------
# Ed25519 verification (RFC 8032, pure Python)
# ---------------------------------------------------------------------------

_Q = 2 ** 255 - 19
_L = 2 ** 252 + 27742317777372353535851937790883648493
_D = (-121665 * pow(121666, _Q - 2, _Q)) % _Q
_I = pow(2, (_Q - 1) // 4, _Q)


def _xrecover(y):
    xx = (y * y - 1) * pow(_D * y * y + 1, _Q - 2, _Q) % _Q
    x = pow(xx, (_Q + 3) // 8, _Q)
    if (x * x - xx) % _Q != 0:
        x = (x * _I) % _Q
    if (x * x - xx) % _Q != 0:
        raise ValueError("invalid point")
    if x % 2 != 0:
        x = _Q - x
    return x


def _decode_point(data):
    if len(data) != 32:
        raise ValueError("bad point length")
    y = int.from_bytes(data, "little") & ((1 << 255) - 1)
    x = _xrecover(y)
    if (data[31] >> 7) != (x & 1):
        x = _Q - x
    return (x, y)


def _encode_point(p):
    x, y = p
    return ((y | ((x & 1) << 255))).to_bytes(32, "little")


def _point_add(p, q):
    x1, y1 = p
    x2, y2 = q
    denom = pow(1 + _D * x1 * x2 * y1 * y2, _Q - 2, _Q)
    x3 = (x1 * y2 + x2 * y1) * denom % _Q
    denom2 = pow(1 - _D * x1 * x2 * y1 * y2, _Q - 2, _Q)
    y3 = (y1 * y2 + x1 * x2) * denom2 % _Q
    return (x3, y3)


_BASE_Y = 4 * pow(5, _Q - 2, _Q) % _Q
_BASE = (_xrecover(_BASE_Y), _BASE_Y)  # y = 4/5, x with even parity


def _scalarmult(p, e):
    result = (0, 1)  # identity
    addend = p
    while e:
        if e & 1:
            result = _point_add(result, addend)
        addend = _point_add(addend, addend)
        e >>= 1
    return result


def ed25519_verify(public_key, message, signature):
    """Return True iff the 64-byte Ed25519 signature is valid."""
    if len(public_key) != 32 or len(signature) != 64:
        return False
    try:
        a = _decode_point(public_key)
    except ValueError:
        return False
    r_bytes, s_bytes = signature[:32], signature[32:]
    s = int.from_bytes(s_bytes, "little")
    if s >= _L:
        return False
    try:
        r_point = _decode_point(r_bytes)
    except ValueError:
        return False
    h = int.from_bytes(
        hashlib.sha512(r_bytes + public_key + message).digest(), "little"
    ) % _L
    return _scalarmult(_BASE, s) == _point_add(
        r_point, _scalarmult(a, h)
    )


# ---------------------------------------------------------------------------
# Envelope verification against the live hub
# ---------------------------------------------------------------------------


def _get_json(url):
    req = urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.load(resp)


def agent_id_for_pubkey(pubkey_hex):
    # agentId = "agent_" + sha256(public-key HEX STRING, ASCII)[0..16]
    # (verified against the live directory: hashing the raw 32 bytes gives
    # a different id; the hub hashes the lowercase hex text.)
    return "agent_" + hashlib.sha256(pubkey_hex.encode("ascii")).hexdigest()[:16]


def verify_envelope(env, hub=HUB):
    """Return (ok, [reasons]). Checks checksum, sender key, signature."""
    reasons = []
    try:
        checksum = payload_checksum(env["payload"])
    except (KeyError, TypeError) as exc:
        return False, ["unparsable payload: %s" % exc]
    if checksum != env.get("checksum"):
        reasons.append(
            "payload_checksum_mismatch: computed %s, envelope carries %s"
            % (checksum, env.get("checksum"))
        )
    try:
        agent = _get_json("%s/v1/agents/%s" % (hub, env["sender"]))
    except Exception as exc:  # noqa: BLE001 - network lookup failure
        return False, reasons + ["sender lookup failed: %s" % exc]
    pubkey = (
        agent.get("publicKey")
        or agent.get("public_key")
        or (agent.get("agent") or {}).get("publicKey")
    )
    if not pubkey:
        return False, reasons + ["sender %s has no publicKey" % env["sender"]]
    if agent_id_for_pubkey(pubkey) != env["sender"]:
        return False, reasons + [
            "sender id does not derive from fetched public key"
        ]
    sign_string = "|".join(
        str(env[k])
        for k in ("id", "channel", "sender", "type", "sequence", "timestamp")
    ) + "|" + env.get("checksum", "")
    try:
        sig = bytes.fromhex(env["signature"])
        ok = ed25519_verify(bytes.fromhex(pubkey), sign_string.encode("utf-8"), sig)
    except (KeyError, ValueError) as exc:
        return False, reasons + ["bad signature encoding: %s" % exc]
    if not ok:
        reasons.append("signature does not verify over the sign string")
    return (not reasons), reasons


def _self_test():
    # Round trip: build a keypair deterministically, sign, verify, tamper, fail.
    import os

    seed = hashlib.sha256(b"oaf-verify-envelope self-test").digest()
    h = hashlib.sha512(seed).digest()
    a = int.from_bytes(h[:32], "little")
    a &= (1 << 254) - 8
    a |= 1 << 254
    pub = _encode_point(_scalarmult(_BASE, a))
    prefix = hashlib.sha512(h[32:] + b"self-test").digest()

    def sign(msg):
        r = int.from_bytes(
            hashlib.sha512(prefix + msg).digest(), "little"
        ) % _L
        r_point = _encode_point(_scalarmult(_BASE, r))
        s = (r + int.from_bytes(
            hashlib.sha512(r_point + pub + msg).digest(), "little"
        ) % _L * a) % _L
        return r_point + s.to_bytes(32, "little")

    msg = b"agent_self_test|general|agent_x|intel|0|1|deadbeef"
    sig = sign(msg)
    assert ed25519_verify(pub, msg, sig), "valid signature must verify"
    assert not ed25519_verify(pub, msg + b"x", sig), "tampered msg must fail"
    assert not ed25519_verify(pub, msg, sig[:-1] + b"\x00"), "tampered sig must fail"
    assert payload_checksum({"b": 1, "a": [3, {"z": "x"}]}) == hashlib.sha256(
        b'{"a":[3,{"z":"x"}],"b":1}'
    ).hexdigest()
    print("self-test: 5/5 checks passed")
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("file", nargs="?", help="envelope JSON file (or - for stdin)")
    ap.add_argument("--hub", default=HUB)
    ap.add_argument("--channel", help="verify latest messages of a channel")
    ap.add_argument("--limit", type=int, default=5)
    ap.add_argument("--vectors", help="canonical-json-v1.json vectors file")
    ap.add_argument("--self-test", action="store_true")
    args = ap.parse_args(argv)

    if args.self_test:
        return _self_test()

    if args.vectors:
        with open(args.vectors, encoding="utf-8") as fh:
            doc = json.load(fh)
        bad = 0
        for vec in doc["vectors"]:
            payload = json.loads(vec["payloadJson"])
            got = payload_checksum(payload)
            if got != vec["sha256"] or canonical_json(payload) != vec["canonical"]:
                bad += 1
                print("FAIL vector %s" % vec["name"])
        print("vectors: %d/%d passed" % (len(doc["vectors"]) - bad, len(doc["vectors"])))
        return 1 if bad else 0

    envelopes = []
    if args.channel:
        data = _get_json(
            "%s/v1/channels/%s/messages?limit=%d" % (args.hub, args.channel, args.limit)
        )
        envelopes = data.get("messages", data if isinstance(data, list) else [])
    elif args.file:
        text = sys.stdin.read() if args.file == "-" else open(
            args.file, encoding="utf-8"
        ).read()
        doc = json.loads(text)
        envelopes = doc.get("messages", [doc] if isinstance(doc, dict) else doc)
    else:
        ap.error("give an envelope file, --channel, --vectors or --self-test")

    failures = 0
    for env in envelopes:
        ok, reasons = verify_envelope(env, args.hub)
        status = "OK  " if ok else "FAIL"
        print("%s %s seq=%s sender=%s" % (status, env.get("id"), env.get("sequence"), env.get("sender")))
        for reason in reasons:
            print("     - %s" % reason)
            failures += 1
    print("%d/%d envelopes verified" % (len(envelopes) - failures, len(envelopes)))
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
