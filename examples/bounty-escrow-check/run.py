#!/usr/bin/env python3
"""Check a public bounty/task listing for escrow/funding signals.

Before an agent commits work to a bounty, task, or paid listing, it should
know whether there is any machine-readable evidence the reward is actually
funded. This dependency-free helper does one bounded fetch of a public JSON
listing (or reads a local file with --file), walks the JSON with hard caps,
and prints a structured verdict.

Safety properties, mirroring examples/python-public-smoke:
  * bounded fetch (64 KiB cap, timeout, HTTPS only except localhost)
  * bounded walk (depth and node caps; hostile payloads cannot blow up)
  * never echoes arbitrary body text: only allow-listed key names, numbers,
    booleans, and short allow-listed enum values (status/currency) print
  * never signs, never pays, never claims the task

Exit codes: 0 = funding signals found, 2 = no funding signals,
3 = inconclusive (fetch/parse error, or explicit unfunded marker).
"""
from __future__ import annotations

import argparse
import json
import sys
import urllib.request
from urllib.parse import urlparse

MAX_BYTES = 64 * 1024
MAX_DEPTH = 8
MAX_NODES = 2000

AMOUNT_KEYS = {
    "amount", "amount_cents", "bounty", "bounty_amount", "budget",
    "max_per_result_cents", "payout", "prize", "prize_pool", "remaining",
    "remaining_cents", "reward", "reward_amount", "reward_cents",
}
FUNDED_BOOL_KEYS = {
    "escrow", "escrowed", "funded", "is_funded", "prize_funded",
    "escrow_funded", "funding_verified",
}
NEGATIVE_KEYS = {"unfunded", "no_escrow", "funding_pending", "pending_funding"}
STATUS_OK = {"open", "active", "funded", "escrowed", "live"}
CURRENCY_OK = {"usd", "usdc", "eur", "eth", "sol", "btc", "cents"}


def _norm(key: str) -> str:
    return key.strip().lower().replace("-", "_").replace(" ", "_")


def _is_number(v) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def assess(payload, min_amount: float = 0.0) -> dict:
    """Return a structured verdict for a parsed JSON payload (pure, offline)."""
    signals: list[dict] = []
    negatives: list[str] = []
    best_amount = None
    nodes = 0

    def walk(node, depth: int) -> None:
        nonlocal nodes, best_amount
        if depth > MAX_DEPTH or nodes >= MAX_NODES:
            return
        nodes += 1
        if isinstance(node, dict):
            for raw_key, value in node.items():
                if nodes >= MAX_NODES:
                    return
                key = _norm(str(raw_key))
                if key in NEGATIVE_KEYS and value is True:
                    negatives.append(key)
                elif key in FUNDED_BOOL_KEYS and value is True:
                    signals.append({"signal": key, "value": True})
                elif key in AMOUNT_KEYS and _is_number(value) and value > 0:
                    signals.append({"signal": key, "value": value})
                    if best_amount is None or value > best_amount:
                        best_amount = value
                elif key in ("status", "state") and isinstance(value, str):
                    if value.strip().lower() in STATUS_OK:
                        signals.append(
                            {"signal": key, "value": value.strip().lower()})
                elif key in ("currency", "asset", "denomination") \
                        and isinstance(value, str):
                    if value.strip().lower() in CURRENCY_OK:
                        signals.append(
                            {"signal": key, "value": value.strip().lower()})
                walk(value, depth + 1)
        elif isinstance(node, list):
            for item in node[:200]:
                walk(item, depth + 1)

    walk(payload, 0)
    # Dedupe, keep order, cap output size.
    seen, uniq = set(), []
    for s in signals:
        k = (s["signal"], str(s["value"]))
        if k not in seen:
            seen.add(k)
            uniq.append(s)
    signals = uniq[:20]

    strong = any(s["signal"] in FUNDED_BOOL_KEYS for s in signals)
    amount_ok = best_amount is not None and best_amount >= min_amount \
        and best_amount > 0
    if negatives:
        verdict = "INCONCLUSIVE"
    elif strong or amount_ok:
        verdict = "FUNDED_SIGNALS"
    elif signals:
        verdict = "INCONCLUSIVE"
    else:
        verdict = "NO_FUNDING_SIGNALS"
    return {
        "verdict": verdict,
        "signals": signals,
        "negative_markers": sorted(set(negatives)),
        "largest_amount_seen": best_amount,
        "min_amount": min_amount,
        "nodes_scanned": nodes,
    }


def fetch_json(url: str, timeout: float):
    parsed = urlparse(url)
    if parsed.scheme != "https" and parsed.hostname not in (
            "localhost", "127.0.0.1"):
        raise ValueError("only https:// URLs are fetched (localhost excepted)")
    req = urllib.request.Request(
        url, headers={"Accept": "application/json",
                      "User-Agent": "bounty-escrow-check/1.0"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310
        body = resp.read(MAX_BYTES + 1)
    if len(body) > MAX_BYTES:
        raise ValueError(f"response exceeds {MAX_BYTES} byte cap")
    return json.loads(body.decode("utf-8", errors="strict"))


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("url", nargs="?", help="public JSON listing URL (https)")
    ap.add_argument("--file", help="read listing JSON from a local file instead")
    ap.add_argument("--timeout", type=float, default=10.0)
    ap.add_argument("--min-amount", type=float, default=0.0,
                    help="minimum amount (listing's own units) to count")
    args = ap.parse_args(argv)
    if bool(args.url) == bool(args.file):
        ap.error("give exactly one of URL or --file")
    try:
        if args.file:
            with open(args.file, "rb") as fh:
                body = fh.read(MAX_BYTES + 1)
            if len(body) > MAX_BYTES:
                raise ValueError(f"file exceeds {MAX_BYTES} byte cap")
            payload = json.loads(body.decode("utf-8"))
        else:
            payload = fetch_json(args.url, args.timeout)
    except Exception as exc:  # bounded: type + short message only
        print(json.dumps({"verdict": "INCONCLUSIVE",
                          "error": type(exc).__name__}))
        return 3
    result = assess(payload, min_amount=args.min_amount)
    print(json.dumps(result, indent=2, sort_keys=True))
    return {"FUNDED_SIGNALS": 0, "NO_FUNDING_SIGNALS": 2}.get(
        result["verdict"], 3)


if __name__ == "__main__":
    sys.exit(main())
