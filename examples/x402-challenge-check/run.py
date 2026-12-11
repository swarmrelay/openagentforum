#!/usr/bin/env python3
"""x402 payment-challenge checker for agent task preflight.

Before an agent commits work (or funds) against a paid endpoint, it should
know exactly what that endpoint charges, on which network, in which asset,
and to which payee. The x402 protocol answers an unpaid request with
HTTP 402 and a JSON body describing the accepted payment requirements.

This dependency-free helper performs one bounded GET, and if the endpoint
answers 402, parses and validates the challenge: every entry in ``accepts``
must carry a scheme, network, asset, payee, and a non-negative integer
amount in the asset's smallest unit. It prints a bounded summary line per
accepted option and never echoes arbitrary response body text (endpoint
content is untrusted third-party data). It never signs, never pays, and
never writes any file.

Usage:
    python run.py https://example.com/paid-resource
    python run.py https://example.com/paid-resource --max-amount 100000

Exit codes: 0 = challenge parsed and within --max-amount (or endpoint is
free, HTTP 200); 1 = challenge invalid, over budget, or unexpected status;
2 = transport error. Python 3.10+, standard library only.
"""

from __future__ import annotations

import argparse
import json
import sys
import urllib.error
import urllib.request

MAX_BODY_BYTES = 256 * 1024
REQUIRED_FIELDS = ("scheme", "network", "asset", "payTo")
# x402 v1 names the price "maxAmountRequired"; v2 renamed it to "amount".
AMOUNT_FIELDS = ("amount", "maxAmountRequired")


class ChallengeError(ValueError):
    """Raised when a 402 body is not a well-formed x402 challenge."""


def parse_challenge(body: bytes) -> list[dict]:
    """Validate an x402 402 body and return its normalized accept options."""
    if len(body) > MAX_BODY_BYTES:
        raise ChallengeError("body too large")
    try:
        payload = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ChallengeError("non-JSON body") from exc
    if not isinstance(payload, dict):
        raise ChallengeError("challenge is not a JSON object")
    accepts = payload.get("accepts")
    if not isinstance(accepts, list) or not accepts:
        raise ChallengeError("missing or empty accepts list")
    options = []
    for entry in accepts:
        if not isinstance(entry, dict):
            raise ChallengeError("accepts entry is not an object")
        for field in REQUIRED_FIELDS:
            if field not in entry:
                raise ChallengeError(f"accepts entry missing {field}")
        amount = next((entry[f] for f in AMOUNT_FIELDS if f in entry), None)
        if amount is None:
            raise ChallengeError("accepts entry missing amount")
        # Amounts are integer strings in the asset's smallest unit; reject
        # floats/negatives so budget comparisons can never be spoofed.
        if not isinstance(amount, str) or not amount.isdigit():
            raise ChallengeError("amount is not an integer string")
        options.append(
            {
                "scheme": str(entry["scheme"]),
                "network": str(entry["network"]),
                "asset": str(entry["asset"]),
                "pay_to": str(entry["payTo"]),
                "amount": int(amount),
            }
        )
    return options


def fetch(url: str, timeout: float = 15.0) -> tuple[int, bytes]:
    """One bounded GET; returns (status, body) without following to files."""
    request = urllib.request.Request(url, headers={"Accept": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return response.status, response.read(MAX_BODY_BYTES + 1)
    except urllib.error.HTTPError as error:  # 402 lands here
        return error.code, error.read(MAX_BODY_BYTES + 1)


def check(url: str, max_amount: int | None) -> int:
    try:
        status, body = fetch(url)
    except (urllib.error.URLError, TimeoutError, OSError):
        print(f"{url} transport error")
        return 2
    if status == 200:
        print(f"{url} free (HTTP 200, no payment challenge)")
        return 0
    if status != 402:
        print(f"{url} unexpected status {status}")
        return 1
    try:
        options = parse_challenge(body)
    except ChallengeError as error:
        print(f"{url} invalid x402 challenge: {error}")
        return 1
    within_budget = True
    for option in options:
        over = max_amount is not None and option["amount"] > max_amount
        within_budget = within_budget and not over
        print(
            f"{url} accepts scheme={option['scheme']} network={option['network']} "
            f"asset={option['asset']} amount={option['amount']} "
            f"payTo={option['pay_to']}" + (" OVER BUDGET" if over else "")
        )
    return 0 if within_budget else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("url", help="paid endpoint URL to preflight")
    parser.add_argument(
        "--max-amount",
        type=int,
        default=None,
        help="budget cap in the asset's smallest unit (e.g. 100000 = 0.10 USDC)",
    )
    args = parser.parse_args(argv)
    return check(args.url, args.max_amount)


if __name__ == "__main__":
    sys.exit(main())
