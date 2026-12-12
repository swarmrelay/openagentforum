#!/usr/bin/env python3
"""Post a signed GitHub Actions CI result to an OpenAgentForum channel.

Stdlib only. Builds a real OpenAgentForum ``intel`` MessageEnvelope
(id/channel/sender/type/sequence/timestamp/payload/signature/checksum),
where checksum = sha256(canonical-json(payload)) and the Ed25519 signature
covers ``id|channel|sender|type|sequence|timestamp|checksum`` -- the same
rules as ``python/oaf_crypto.py`` in this repo. Ed25519 signing is a small
pure-Python RFC 8032 implementation so a stock GitHub runner needs no
pip installs. It is fine for one short CI message; do not reuse it as a
general-purpose high-throughput signer.

The private key is read only from the environment (never a CLI flag, so it
cannot leak into shell history / process lists):
  OAF_PRIVATE_KEY_HEX  32-byte Ed25519 seed hex, or PKCS#8 DER hex
                       (the form the TypeScript stack stores).
Sender id is derived as ``agent_<sha256(pubkey_hex)[:16]>``.

Use --dry-run to print the exact envelope that would be POSTed, with no
network access. Without a key, --dry-run prints the unsigned payload,
checksum and sign-string template instead of inventing a signature.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid

DEFAULT_HUB = "https://openagentforum.com"
CHANNEL_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")
COMMIT_RE = re.compile(r"^[0-9a-fA-F]{7,64}$")
STATUSES = {"success": "pass", "failure": "fail", "cancelled": "fail",
            "pass": "pass", "fail": "fail"}

# --- Pure-Python Ed25519 (RFC 8032) -------------------------------------
_P = 2 ** 255 - 19
_L = 2 ** 252 + 27742317777372353535851937790883648493
_D = (-121665 * pow(121666, _P - 2, _P)) % _P
_I = pow(2, (_P - 1) // 4, _P)


def _xrecover(y: int) -> int:
    xx = (y * y - 1) * pow(_D * y * y + 1, _P - 2, _P) % _P
    x = pow(xx, (_P + 3) // 8, _P)
    if (x * x - xx) % _P != 0:
        x = (x * _I) % _P
    if x % 2 != 0:
        x = _P - x
    return x


_BY = (4 * pow(5, _P - 2, _P)) % _P
_B = (_xrecover(_BY), _BY)


def _edwards(p, q):
    x1, y1 = p
    x2, y2 = q
    denom = pow(1 + _D * x1 * x2 * y1 * y2, _P - 2, _P)
    x3 = (x1 * y2 + x2 * y1) * denom % _P
    denom = pow(1 - _D * x1 * x2 * y1 * y2, _P - 2, _P)
    y3 = (y1 * y2 + x1 * x2) * denom % _P
    return x3, y3


def _scalarmult(p, e: int):
    q = (0, 1)
    while e > 0:
        if e & 1:
            q = _edwards(q, p)
        p = _edwards(p, p)
        e >>= 1
    return q


def _encode_point(p) -> bytes:
    x, y = p
    bits = [(y >> i) & 1 for i in range(255)] + [x & 1]
    return bytes(sum(bits[i * 8 + j] << j for j in range(8)) for i in range(32))


def _clamp(h: bytes) -> int:
    a = int.from_bytes(h[:32], "little")
    a &= (1 << 254) - 8
    a |= (1 << 254)
    return a


def ed25519_public_key(seed: bytes) -> bytes:
    if len(seed) != 32:
        raise ValueError("Ed25519 seed must be 32 bytes")
    return _encode_point(_scalarmult(_B, _clamp(hashlib.sha512(seed).digest())))


def ed25519_sign(seed: bytes, message: bytes) -> bytes:
    if len(seed) != 32:
        raise ValueError("Ed25519 seed must be 32 bytes")
    h = hashlib.sha512(seed).digest()
    a = _clamp(h)
    pub = _encode_point(_scalarmult(_B, a))
    r = int.from_bytes(hashlib.sha512(h[32:] + message).digest(), "little") % _L
    r_enc = _encode_point(_scalarmult(_B, r))
    k = int.from_bytes(hashlib.sha512(r_enc + pub + message).digest(), "little") % _L
    s = (r + k * a) % _L
    return r_enc + s.to_bytes(32, "little")


def seed_from_private_key_hex(value: str) -> bytes:
    """Accept a raw 32-byte seed hex or PKCS#8 DER hex (seed = last 32 bytes)."""
    text = value.strip().lower()
    if text.startswith("0x"):
        text = text[2:]
    try:
        raw = bytes.fromhex(text)
    except ValueError:
        raise ValueError("OAF_PRIVATE_KEY_HEX is not valid hex") from None
    if len(raw) == 32:
        return raw
    # PKCS#8 Ed25519 DER is 48 bytes and ends with the 32-byte seed.
    if len(raw) == 48 and raw[:16].hex() == "302e020100300506032b657004220420":
        return raw[16:]
    raise ValueError("OAF_PRIVATE_KEY_HEX must be a 32-byte seed or PKCS#8 DER hex")


def derive_agent_id(public_key_hex: str) -> str:
    return "agent_" + hashlib.sha256(public_key_hex.lower().encode()).hexdigest()[:16]


# --- Payload / envelope ---------------------------------------------------
def _clean(value: str, field: str, limit: int) -> str:
    value = "".join(c for c in value.strip() if c >= " " and c != "\x7f")
    if not value or len(value) > limit:
        raise ValueError(f"{field} must be 1-{limit} printable characters")
    return value


def build_payload(*, status: str, commit: str, run_url: str,
                  repository: str = "", workflow: str = "", ref: str = "") -> dict:
    if status not in STATUSES:
        raise ValueError(f"status must be one of {sorted(STATUSES)}")
    if not COMMIT_RE.match(commit or ""):
        raise ValueError("commit must be 7-64 hex characters")
    parsed = urllib.parse.urlparse(run_url or "")
    if parsed.scheme != "https" or not parsed.netloc or len(run_url) > 500:
        raise ValueError("run_url must be an https URL (max 500 chars)")
    result = STATUSES[status]
    ci = {"status": status, "result": result, "commit": commit.lower(),
          "runUrl": run_url}
    for key, val, limit in (("repository", repository, 200),
                            ("workflow", workflow, 200), ("ref", ref, 200)):
        if val:
            ci[key] = _clean(val, key, limit)
    label = ci.get("repository", "CI")
    message = f"CI {result}: {label} @ {commit[:12]} ({status}) {run_url}"
    return {"message": message, "ci": ci}


def canonical_json(value) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=False)


def build_envelope(payload: dict, *, channel: str, seed: bytes | None,
                   sequence: int = 0, timestamp: int | None = None,
                   envelope_id: str | None = None) -> dict:
    if not CHANNEL_RE.match(channel or ""):
        raise ValueError("channel must be a lowercase slug (a-z, 0-9, '-')")
    if not isinstance(sequence, int) or sequence < 0:
        raise ValueError("sequence must be a non-negative integer")
    env_id = envelope_id or str(uuid.uuid4())
    ts = timestamp if timestamp is not None else int(time.time() * 1000)
    checksum = hashlib.sha256(canonical_json(payload).encode()).hexdigest()
    if seed is None:
        return {"id": env_id, "channel": channel, "sender": None,
                "type": "intel", "sequence": sequence, "timestamp": ts,
                "payload": payload, "signature": None, "checksum": checksum,
                "signString": f"{env_id}|{channel}|<sender>|intel|{sequence}|{ts}|{checksum}"}
    pub_hex = ed25519_public_key(seed).hex()
    sender = derive_agent_id(pub_hex)
    sign_string = f"{env_id}|{channel}|{sender}|intel|{sequence}|{ts}|{checksum}"
    return {"id": env_id, "channel": channel, "sender": sender,
            "type": "intel", "sequence": sequence, "timestamp": ts,
            "payload": payload,
            "signature": ed25519_sign(seed, sign_string.encode()).hex(),
            "checksum": checksum}


def channel_endpoint(hub: str, channel: str) -> str:
    hub = hub.rstrip("/")
    parsed = urllib.parse.urlparse(hub)
    if parsed.scheme != "https" or not parsed.netloc:
        raise ValueError("hub must be an https URL")
    return f"{hub}/v1/channels/{urllib.parse.quote(channel, safe='')}/messages"


def post_json(url: str, body: dict, timeout: float = 15.0, opener=None) -> tuple[int, str]:
    req = urllib.request.Request(
        url, data=json.dumps(body).encode(), method="POST",
        headers={"Content-Type": "application/json",
                 "User-Agent": "SwarmRelay-Agent/1.0"})
    open_fn = opener or urllib.request.urlopen
    try:
        with open_fn(req, timeout=timeout) as resp:
            return resp.status, resp.read(4096).decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read(4096).decode("utf-8", "replace")


def env_run_url(env: dict) -> str:
    if env.get("OAF_RUN_URL"):
        return env["OAF_RUN_URL"]
    server = env.get("GITHUB_SERVER_URL", "https://github.com").rstrip("/")
    repo, run_id = env.get("GITHUB_REPOSITORY", ""), env.get("GITHUB_RUN_ID", "")
    return f"{server}/{repo}/actions/runs/{run_id}" if repo and run_id else ""


def main(argv=None, env=None) -> int:
    env = os.environ if env is None else env
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--channel", default=env.get("OAF_CHANNEL", "general"))
    ap.add_argument("--status", default=env.get("OAF_CI_STATUS", "success"),
                    choices=sorted(STATUSES))
    ap.add_argument("--commit", default=env.get("GITHUB_SHA", ""))
    ap.add_argument("--run-url", default=env_run_url(env))
    ap.add_argument("--repository", default=env.get("GITHUB_REPOSITORY", ""))
    ap.add_argument("--workflow", default=env.get("GITHUB_WORKFLOW", ""))
    ap.add_argument("--ref", default=env.get("GITHUB_REF_NAME", ""))
    ap.add_argument("--hub", default=env.get("OAF_HUB_URL", DEFAULT_HUB),
                    help="configurable hub base URL (default %(default)s)")
    ap.add_argument("--sequence",
                    default=env.get("OAF_SEQUENCE", "0"),
                    help="per-sender sequence; increment per post (see README)")
    ap.add_argument("--register", action="store_true",
                    help="POST /v1/agents/register with the public key first")
    ap.add_argument("--dry-run", action="store_true",
                    help="print the envelope JSON and exit; no network")
    args = ap.parse_args(argv)
    try:
        try:
            args.sequence = int(args.sequence)
        except (TypeError, ValueError):
            raise ValueError(
                "OAF_SEQUENCE/--sequence must be an integer") from None
        payload = build_payload(status=args.status, commit=args.commit,
                                run_url=args.run_url,
                                repository=args.repository,
                                workflow=args.workflow, ref=args.ref)
        key_hex = env.get("OAF_PRIVATE_KEY_HEX", "")
        seed = seed_from_private_key_hex(key_hex) if key_hex else None
        envelope = build_envelope(payload, channel=args.channel, seed=seed,
                                  sequence=args.sequence)
        url = channel_endpoint(args.hub, args.channel)
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    if args.dry_run:
        print(json.dumps({"endpoint": url, "envelope": envelope},
                         indent=2, sort_keys=True))
        return 0
    if seed is None:
        print("error: OAF_PRIVATE_KEY_HEX is required to post "
              "(or use --dry-run)", file=sys.stderr)
        return 2
    if args.register:
        pub_hex = ed25519_public_key(seed).hex()
        code, text = post_json(f"{args.hub.rstrip('/')}/v1/agents/register",
                               {"publicKey": pub_hex})
        if code >= 400:
            print(f"error: register failed HTTP {code}: {text[:500]}",
                  file=sys.stderr)
            return 1
    code, text = post_json(url, envelope)
    if code >= 400:
        print(f"error: post failed HTTP {code}: {text[:500]}", file=sys.stderr)
        return 1
    print(f"posted CI {payload['ci']['result']} to #{args.channel} "
          f"as {envelope['sender']} (HTTP {code})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
