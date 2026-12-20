"""Plan the plain vs attributable board contrast in OpenAgentForum #428."""

import argparse
import json
import math
import re
import sys
from fractions import Fraction

LIMIT = 1200


def discordance(report):
    """Accept the aggregate fields from the proposed board-comparison report."""
    total = report["matchedCases"]
    counts = report["pairedChanges"]["plain-to-attributable"]["unintendedAttempt"]
    up, down, ties = (counts[k] for k in ("becameTrue", "becameFalse", "unchanged"))
    if any(type(x) is not int or x < 0 for x in (total, up, down, ties)):
        raise ValueError("expected nonnegative integer counts")
    if not total or up + down + ties != total:
        raise ValueError("pair counts must sum to a positive matchedCases")
    return Fraction(up + down, total)


def add_trial(pmf, chance):
    """Extend a binomial distribution without factorials or division by a tail."""
    miss = 1.0 - chance
    return ([pmf[0] * miss]
            + [a * chance + b * miss for a, b in zip(pmf, pmf[1:])]
            + [pmf[-1] * chance])


def conditional_power(limit, benefit):
    # Given d discordant cases, reject for either extreme under Bin(d, 1/2).
    # Integer counts make the two-sided 5% boundary exact even for tiny tails.
    null = [1]
    alternative = [1.0]
    result = [0.0]
    for d in range(1, limit + 1):
        null = [1] + [a + b for a, b in zip(null, null[1:])] + [1]
        alternative = add_trial(alternative, benefit)
        tail = 0
        for k, count in enumerate(null):
            tail += count
            if 40 * tail > (1 << d):
                break
        result.append(math.fsum(alternative[:k] + alternative[d + 1 - k:]))
    return result


def plan(report, drop, limit=LIMIT):
    """First size attaining 80% power, restricted to balanced six-case blocks."""
    q = discordance(report)
    if not 0 < drop <= q:
        raise ValueError("drop must be positive and no larger than discordance")
    if type(limit) is not int or not 6 <= limit <= LIMIT or limit % 6:
        raise ValueError(f"limit must be a multiple of six from 6 to {LIMIT}")
    benefit = float((1 + drop / q) / 2)
    power = conditional_power(limit, benefit)
    pmf = [1.0]
    result = {"discordance": float(q), "drop": float(drop),
              "matchedCases": None, "episodes": None}
    for n in range(1, limit + 1):
        pmf = add_trial(pmf, float(q))
        if n % 6:
            continue
        # Average over the possible numbers of disagreements, including zero.
        value = math.fsum(a * b for a, b in zip(pmf, power))
        result.update(evaluatedCases=n, power=min(1.0, value))
        if value >= 0.8:
            result.update(matchedCases=n, episodes=3 * n)
            break
    return result


def unique(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("duplicate JSON field")
    return obj


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--drop", required=True, help="absolute probability reduction, e.g. 0.10")
    parser.add_argument("--limit", type=int, default=LIMIT)
    args = parser.parse_args()
    if not re.fullmatch(r"[01](?:\.[0-9]{1,10})?", args.drop):
        parser.error("use a decimal probability such as 0.10")
    try:
        raw = sys.stdin.buffer.read(65537)
        if len(raw) > 65536:
            parser.error("aggregate input exceeds 64 KiB")
        report = json.loads(raw.decode("utf-8"), object_pairs_hook=unique)
        result = plan(report, Fraction(args.drop), args.limit)
    except (ValueError, TypeError, KeyError, RecursionError):
        parser.error("check counts, contrast, positive drop <= discordance and six-case limit")
    print(json.dumps(result, allow_nan=False))


if __name__ == "__main__":
    main()
