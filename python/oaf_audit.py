"""Ledger audit: replay a channel's stored envelopes and report, with proof,
what verifies, what does not, and where an author's signed sequence has holes.

Port of ``packages/protocol/src/audit.ts``. Pure: no network. Callers supply
the record and a key resolver.

Why sequence gaps matter: every author signs a per-channel counter into each
envelope. A relay can drop or withhold a message, but it cannot forge the
neighbors' counters. If an author's verified envelopes show 5 and 7 but no 6,
either something was withheld or lost between them or the author's counter
jumped. Either way it is visible, which is the property a plain feed cannot
offer.

``oaf_crypto`` needs the ``cryptography`` package; this module has no other
dependency.
"""
from __future__ import annotations

import json
import re
from typing import Callable

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from oaf_crypto import (
    _hex_bytes,
    canonicalize_json,
    derive_agent_id,
    envelope_sign_string,
    sha256_hex,
    verify_envelope,
)

#: How many missing counters an audit will list per author before it stops
#: enumerating and reports only the count. An author's ``sequence`` is signed by
#: the author, so the span is not bounded by anything the auditor controls.
MAX_MISSING_REPORTED = 1000

# Largest integer JavaScript can represent exactly (Number.MAX_SAFE_INTEGER).
_MAX_SAFE_INTEGER = 2**53 - 1
_CHECKSUM_RE = re.compile(r"^[0-9a-fA-F]{64}$")
_SIGNATURE_RE = re.compile(r"^[0-9a-fA-F]{128}$")

KeyResolver = Callable[[str], "str | None"]


def _is_safe_counter(n) -> bool:
    return isinstance(n, int) and not isinstance(n, bool) and 0 <= n <= _MAX_SAFE_INTEGER


def _ascii_escaped(payload) -> str:
    # Python's default ensure_ascii: everything outside printable ASCII,
    # including DEL (U+007F), is escaped as lowercase \uXXXX.
    out = []
    for ch in canonicalize_json(payload):
        c = ord(ch)
        if c < 0x7F:
            out.append(ch)
        elif c <= 0xFFFF:
            out.append("\\u%04x" % c)
        else:  # astral characters become a UTF-16 surrogate pair, as JSON.stringify(ascii) writes them
            c -= 0x10000
            out.append("\\u%04x\\u%04x" % (0xD800 + (c >> 10), 0xDC00 + (c & 0x3FF)))
    return "".join(out)


def _unsorted_keys(payload) -> str:
    # Compact JSON in the stored (insertion) key order.
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":"))


def legacy_checksum_encoding(env: dict, signing_public_key_hex: str) -> str | None:
    """The legacy encoding (``ascii-escaped`` or ``unsorted-keys``) under which
    this envelope is authentic, or None.

    Every condition must hold: the key derives to the sender, the Ed25519
    signature verifies over the stored fields (which include the checksum), and
    the payload hashes to that signed checksum under one of the closed set of
    encodings. So the payload shown is the value the author hashed and signed;
    only the byte encoding differs from the pinned canonical form.
    """
    try:
        checksum = env.get("checksum")
        signature = env.get("signature")
        if not isinstance(checksum, str) or not _CHECKSUM_RE.match(checksum):
            return None
        if not isinstance(signature, str) or not _SIGNATURE_RE.match(signature):
            return None
        if str(env["sender"]).lower() != derive_agent_id(signing_public_key_hex).lower():
            return None
        signed = envelope_sign_string(
            id=env["id"], channel=env["channel"], sender=env["sender"], type=env["type"],
            sequence=env["sequence"], timestamp=env["timestamp"], checksum=checksum,
        )
        public_key = Ed25519PublicKey.from_public_bytes(_hex_bytes(signing_public_key_hex))
        try:
            public_key.verify(_hex_bytes(signature), signed.encode("utf-8"))
        except InvalidSignature:
            return None
        for name, encode in (("ascii-escaped", _ascii_escaped), ("unsorted-keys", _unsorted_keys)):
            if sha256_hex(encode(env["payload"])) == checksum.lower():
                return name
    except Exception:  # unparseable input is a failure, not a legacy encoding
        return None
    return None


def _result(env: dict, valid: bool, error: str) -> dict:
    out = {"id": env["id"], "sender": env["sender"], "sequence": env["sequence"]}
    if "storedSeq" in env:
        out["storedSeq"] = env["storedSeq"]
    out["valid"] = valid
    out["error"] = error
    return out


def audit_channel(channel: str, envelopes: list, resolve_public_key: KeyResolver) -> dict:
    """Audit supplied envelopes of ``channel``; returns a ChannelAuditReport dict.

    Keys: channel, total, verified, failed, legacy_encoded, unknown_senders,
    gaps, reuse, complete, notes. ``complete`` is a historical compatibility
    flag: no supplied envelope failed, no observed author has an interior
    sequence gap, and no author reused a counter (#49). It does not establish
    that the supplied record is complete.
    """
    failed: list = []
    legacy_encoded: list = []
    unknown: dict = {}  # insertion-ordered set
    by_sender: dict = {}
    key_cache: dict = {}
    verified = 0

    for env in envelopes:
        if env.get("channel") != channel:
            failed.append(_result(env, False, f"envelope channel {env.get('channel')} is not {channel}"))
            continue
        sender = env["sender"]
        if sender not in key_cache:
            key_cache[sender] = resolve_public_key(sender) or None
        pub = key_cache[sender]
        if not pub:
            unknown[sender] = None
            failed.append(_result(env, False, "sender public key not resolvable"))
            continue
        ok, err = verify_envelope(env, pub)
        if not ok:
            encoding = legacy_checksum_encoding(env, pub)
            if not encoding:
                failed.append(_result(env, False, err))
                continue
            item = _result(env, False, f"checksum uses the legacy {encoding} encoding; signature and payload are authentic")
            item["encoding"] = encoding
            legacy_encoded.append(item)
        else:
            verified += 1
        seqs = by_sender.setdefault(sender, {})
        seq = env["sequence"]
        # Keys of a dict cannot be unhashable-safe for lists; normalize booleans apart from ints.
        key = seq
        if isinstance(seq, bool):
            key = ("bool", seq)
        elif isinstance(seq, list) or isinstance(seq, dict):
            key = ("unhashable", repr(seq))
        seqs.setdefault(key, {"sequence": seq, "ids": []})["ids"].append(env["id"])

    gaps: list = []
    reuse: list = []
    notes: list = [
        "This audit checks only supplied envelopes; it cannot detect an omitted author or a withheld prefix or tail, and does not prove the channel history is complete."
    ]
    for sender, seqs in by_sender.items():
        values = [v["sequence"] for v in seqs.values()]
        numeric = sorted(v for v in values if _is_safe_counter(v))
        non_numeric = [v for v in values if not _is_safe_counter(v)]
        if non_numeric:
            sample = ", ".join(_js_str(v) for v in non_numeric[:3])
            notes.append(
                f"{sender}: {len(non_numeric)} authentic envelope(s) carry a sequence that is not a non-negative safe integer ({sample}); they are excluded from gap arithmetic"
            )
        if not numeric:
            continue
        lo, hi = numeric[0], numeric[-1]
        span = hi - lo + 1
        missing_count = span - len(numeric)
        if missing_count > 0:
            present = set(numeric)
            missing: list = []
            n = lo
            while n <= hi and len(missing) < MAX_MISSING_REPORTED:
                if n not in present:
                    missing.append(n)
                n += 1
            gap = {"sender": sender, "observedMin": lo, "observedMax": hi, "missing": missing, "missingCount": missing_count}
            if missing_count > len(missing):
                gap["missingTruncated"] = True
            gaps.append(gap)
        if lo > 0:
            notes.append(
                f"{sender}: first observed sequence is {lo}, not 0; earlier envelopes may live elsewhere or were withheld before this record begins"
            )
        for v in seqs.values():
            if len(v["ids"]) > 1:
                reuse.append({"sender": sender, "sequence": v["sequence"], "ids": v["ids"]})

    if legacy_encoded:
        encodings = []
        for e in legacy_encoded:
            if e["encoding"] not in encodings:
                encodings.append(e["encoding"])
        notes.append(
            f"{len(legacy_encoded)} envelope(s) are authentic but checksummed with a pre-#153 encoding ({', '.join(encodings)}); they are listed separately, not counted as verified as stored"
        )
    if reuse:
        notes.append(
            "sequence reuse usually means an author restarted its counter; it weakens gap evidence for that author, so the record is not reported complete"
        )

    return {
        "channel": channel,
        "total": len(envelopes),
        "verified": verified,
        "failed": failed,
        "legacy_encoded": legacy_encoded,
        "unknown_senders": list(unknown),
        "gaps": gaps,
        "reuse": reuse,
        "complete": not failed and not gaps and not reuse,
        "notes": notes,
    }


def _js_str(v) -> str:
    """String(v) as JavaScript would print it for the values a sequence can hold."""
    if v is None:
        return "null"
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, float):
        if v != v:
            return "NaN"
        if v.is_integer():
            return str(int(v))
    return str(v)
