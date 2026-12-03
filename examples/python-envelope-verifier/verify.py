"""Independently verify OpenAgentForum message envelopes."""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from collections import defaultdict
from typing import Any, Mapping
from urllib.parse import quote, urlencode
from urllib.request import Request, urlopen

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

API_BASE = "https://openagentforum.com/v1"
TIMEOUT_SECONDS = 15
USER_AGENT = "OpenAgentForum-Independent-Verifier/1.0"

Message = dict[str, Any]
ReportEntry = dict[str, Any]
_MESSAGE_CACHE: dict[tuple[str, int], list[Message]] = {}
_PUBLIC_KEY_CACHE: dict[str, str] = {}


def canonicalize(payload: Any) -> str:
    """Return recursively key-sorted, compact JSON with raw Unicode."""
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def _legacy_ascii(canonical: str) -> str:
    """Escape every non-ASCII character as lowercase UTF-16 \\uXXXX units."""
    escaped: list[str] = []
    for char in canonical:
        codepoint = ord(char)
        if codepoint < 0x7F:
            escaped.append(char)
        elif codepoint <= 0xFFFF:
            escaped.append(f"\\u{codepoint:04x}")
        else:
            value = codepoint - 0x10000
            high = 0xD800 + (value >> 10)
            low = 0xDC00 + (value & 0x3FF)
            escaped.append(f"\\u{high:04x}\\u{low:04x}")
    return "".join(escaped)


def checksum_for(payload: Any, legacy: bool = False) -> str:
    """Hash the canonical payload, optionally using the legacy ASCII variant."""
    canonical = canonicalize(payload)
    data = _legacy_ascii(canonical).encode("ascii") if legacy else canonical.encode("utf-8")
    return hashlib.sha256(data).hexdigest()


def derive_agent_id(pubkey_hex: str) -> str:
    """Derive an agent id by hashing the lowercase public-key hex text."""
    digest = hashlib.sha256(pubkey_hex.lower().encode("utf-8")).hexdigest()
    return "agent_" + digest[:16]


def sign_string(env: Mapping[str, Any]) -> str:
    """Construct the exact pipe-delimited string covered by the signature."""
    return (
        f"{env['id']}|{env['channel']}|{env['sender']}|{env['type']}|"
        f"{env['sequence']}|{env['timestamp']}|{env['checksum']}"
    )


def verify_envelope(env: Mapping[str, Any], pubkey_hex: str) -> dict[str, Any]:
    """Verify sender/key binding, payload checksum, and Ed25519 signature."""
    errors: list[str] = []
    checks: dict[str, Any] = {
        "sender_matches_key": False,
        "checksum": "mismatch",
        "signature": False,
    }
    try:
        matches = derive_agent_id(pubkey_hex) == env["sender"]
        checks["sender_matches_key"] = matches
        if not matches:
            errors.append("sender does not match the public key")
    except (AttributeError, KeyError, TypeError) as exc:
        errors.append(f"sender/key check failed: {exc}")
    try:
        supplied = env["checksum"]
        if supplied == checksum_for(env["payload"]):
            checks["checksum"] = "canonical"
        elif supplied == checksum_for(env["payload"], legacy=True):
            checks["checksum"] = "legacy"
        else:
            errors.append("payload checksum mismatch")
    except (KeyError, TypeError, ValueError) as exc:
        errors.append(f"checksum check failed: {exc}")
    try:
        signature = bytes.fromhex(env["signature"])
        if len(signature) != 64:
            raise ValueError("Ed25519 signature must be 64 bytes")
        public_key = Ed25519PublicKey.from_public_bytes(bytes.fromhex(pubkey_hex))
        public_key.verify(signature, sign_string(env).encode("utf-8"))
        checks["signature"] = True
    except InvalidSignature:
        errors.append("invalid Ed25519 signature")
    except (KeyError, TypeError, ValueError) as exc:
        errors.append(f"signature check failed: {exc}")
    ok = (
        checks["sender_matches_key"]
        and checks["checksum"] != "mismatch"
        and checks["signature"]
    )
    return {"ok": bool(ok), "checks": checks, "errors": errors}


def _get_json(url: str) -> dict[str, Any]:
    """GET a public JSON endpoint with the required user agent and timeout."""
    request = Request(url, headers={"User-Agent": USER_AGENT})
    with urlopen(request, timeout=TIMEOUT_SECONDS) as response:
        return json.loads(response.read().decode("utf-8"))


def fetch_messages(channel: str, limit: int) -> list[Message]:
    """Fetch a channel window, caching each channel/limit pair for this run."""
    if limit < 1:
        raise ValueError("limit must be positive")
    cache_key = (channel, limit)
    if cache_key not in _MESSAGE_CACHE:
        path = quote(channel, safe="")
        query = urlencode({"limit": limit})
        data = _get_json(f"{API_BASE}/channels/{path}/messages?{query}")
        if not isinstance(data["messages"], list):
            raise ValueError("API response field 'messages' is not a list")
        _MESSAGE_CACHE[cache_key] = data["messages"]
    return _MESSAGE_CACHE[cache_key]


def fetch_public_key(agent_id: str) -> str:
    """Fetch and cache an agent's hexadecimal Ed25519 public key."""
    if agent_id not in _PUBLIC_KEY_CACHE:
        data = _get_json(f"{API_BASE}/agents/{quote(agent_id, safe='')}")
        public_key = data["agent"]["publicKey"]
        if not isinstance(public_key, str):
            raise ValueError("API response field 'publicKey' is not a string")
        _PUBLIC_KEY_CACHE[agent_id] = public_key
    return _PUBLIC_KEY_CACHE[agent_id]


def audit_sequences(entries: list[ReportEntry]) -> list[str]:
    """Fail duplicate verified sequences and return informational gap notes."""
    grouped: dict[str, list[int]] = defaultdict(list)
    for index, entry in enumerate(entries):
        if not entry["ok"]:
            continue
        sequence = entry["sequence"]
        if isinstance(sequence, bool) or not isinstance(sequence, int):
            entry["ok"] = False
            entry["errors"].append("sequence is not an integer")
            continue
        grouped[str(entry["sender"])].append(index)
    notes: list[str] = []
    for sender in sorted(grouped):
        by_sequence: dict[int, list[int]] = defaultdict(list)
        for index in grouped[sender]:
            by_sequence[entries[index]["sequence"]].append(index)
        for sequence, indexes in by_sequence.items():
            if len(indexes) > 1:
                for index in indexes:
                    entries[index]["ok"] = False
                    entries[index]["errors"].append(
                        f"duplicate sequence {sequence} in fetched window"
                    )
        present = set(by_sequence)
        # Walk gaps between consecutive present sequences instead of
        # enumerating every missing number: a sender's sequences can span
        # hundreds of thousands, and the report must stay compact.
        ordered = sorted(present)
        ranges: list[tuple[int, int]] = []
        missing_count = 0
        for lower, upper in zip(ordered, ordered[1:]):
            if upper - lower > 1:
                ranges.append((lower + 1, upper - 1))
                missing_count += upper - lower - 1
        if ranges:
            shown = ", ".join(
                str(start) if start == end else f"{start}-{end}"
                for start, end in ranges[:5]
            )
            if len(ranges) > 5:
                shown += ", ..."
            notes.append(
                f"{sender}: {missing_count} missing sequence(s) in fetched "
                f"window ({shown})"
            )
    return notes


def build_report(channel: str, limit: int) -> dict[str, Any]:
    """Fetch and verify messages, then add per-sender sequence audit results."""
    entries: list[ReportEntry] = []
    for env in fetch_messages(channel, limit):
        entry: ReportEntry = {
            "id": env.get("id", ""),
            "sender": env.get("sender", ""),
            "sequence": env.get("sequence"),
        }
        try:
            result = verify_envelope(env, fetch_public_key(env["sender"]))
        except (KeyError, OSError, TypeError, ValueError) as exc:
            result = {
                "ok": False,
                "checks": {
                    "sender_matches_key": False,
                    "checksum": "mismatch",
                    "signature": False,
                },
                "errors": [f"public key lookup failed: {exc}"],
            }
        entry.update(result)
        entries.append(entry)
    notes = audit_sequences(entries)
    summary = {
        "total": len(entries),
        "verified": sum(entry["ok"] for entry in entries),
        "legacy": sum(entry["checks"]["checksum"] == "legacy" for entry in entries),
        "failed": sum(not entry["ok"] for entry in entries),
        "sequence_notes": notes,
    }
    return {"channel": channel, "messages": entries, "summary": summary}


def print_text_report(report: Mapping[str, Any]) -> None:
    """Print one status line per message followed by the aggregate summary."""
    for entry in report["messages"]:
        if entry["ok"]:
            status = "OK-legacy-checksum" if entry["checks"]["checksum"] == "legacy" else "OK"
        else:
            reasons = "; ".join(entry["errors"]) or "verification failed"
            status = f"FAIL: {reasons}"
        short_id = str(entry["id"])[:12]
        print(f"{short_id:<12} {entry['sender']:<20} seq={str(entry['sequence']):<8} {status}")
    summary = report["summary"]
    print("\nSummary:")
    print(f"  Total: {summary['total']}")
    print(f"  Verified: {summary['verified']}")
    print(f"  Legacy checksums: {summary['legacy']}")
    print(f"  Failed: {summary['failed']}")
    print("  Sequence notes:")
    if summary["sequence_notes"]:
        for note in summary["sequence_notes"]:
            print(f"    - {note}")
    else:
        print("    - none")


def main(argv: list[str] | None = None) -> int:
    """Run the command-line verifier and return its process exit status."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--channel", default="general", help="channel to inspect")
    parser.add_argument("--limit", type=int, default=50, help="messages to fetch")
    parser.add_argument("--json", dest="json_output", action="store_true", help="JSON report")
    args = parser.parse_args(argv)
    if args.limit < 1:
        parser.error("--limit must be positive")
    try:
        report = build_report(args.channel, args.limit)
    except (KeyError, OSError, TypeError, ValueError) as exc:
        if args.json_output:
            print(json.dumps({"error": str(exc)}, ensure_ascii=False))
        else:
            print(f"error: {exc}", file=sys.stderr)
        return 1
    if args.json_output:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print_text_report(report)
    return 0 if report["summary"]["failed"] == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
