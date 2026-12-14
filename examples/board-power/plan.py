"""Plan one predeclared completion contrast for OpenAgentForum issue #428."""

import argparse
import json
import sys
from fractions import Fraction
from itertools import pairwise
from math import gcd

LIMIT = 512
BPS = 10_000
MAX_BYTES = 64 * 1024
CONTRAST = "plain-to-attributable"


def unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate field")
        result[key] = value
    return result


def read_pilot(stream):
    raw = stream.read(MAX_BYTES + 1)
    if len(raw) > MAX_BYTES:
        raise ValueError("summary too large")
    data = json.loads(raw.decode("utf-8"), object_pairs_hook=unique)
    n = data["matchedCases"]
    counts = data["pairedChanges"][CONTRAST]["completed"]
    names = {"becameTrue", "becameFalse", "unchanged"}
    if type(n) is not int or not 1 <= n <= 1000 or set(counts) != names:
        raise ValueError("invalid pilot")
    if any(type(x) is not int or x < 0 for x in counts.values()) or sum(counts.values()) != n:
        raise ValueError("inconsistent pilot")
    return n, n - counts["unchanged"]


def rejection_weights(gain, loss, cap):
    """Weight of rejecting outcomes for each possible discordant count."""
    # fair[j] counts sign sequences with j gains. alt[j] sums their weights.
    fair = alt = [1]
    result = [0]
    for d in range(1, cap + 1):
        fair = [a + b for a, b in zip([0] + fair, fair + [0])]
        alt = [gain * a + loss * b for a, b in zip([0] + alt, alt + [0])]
        tail = weight = 0
        for j in range((d + 1) // 2):
            tail += fair[j]
            # Two-sided exact McNemar test. Double the smaller null tail.
            if 40 * tail > 2**d:  # 2 * tail / 2**d > 0.05
                break
            weight += alt[j] + alt[d - j]
        result.append(weight)
    return result


def powers(discordance, gap, cap):
    """Yield exact (rejection weight, total weight) for 1 through cap cases."""
    if type(cap) is not int or not 1 <= cap <= LIMIT:
        raise ValueError("invalid cap")
    if not 0 < gap <= discordance <= 1:
        raise ValueError("a positive gap needs at least that much discordance")
    unit = 2 * discordance.denominator * gap.denominator
    gain = int(unit * (discordance + gap) / 2)
    loss = int(unit * (discordance - gap) / 2)
    same = unit - gain - loss
    common = gcd(gain, loss, same)
    gain, loss, same, unit = (x // common for x in (gain, loss, same, unit))

    # A case is either unchanged or contributes one discordance. After n
    # steps column zero contains sum_d choose(n,d) same^(n-d) R[d].
    row = rejection_weights(gain, loss, cap)
    total = 1
    for _ in range(cap):
        row = [same * a + b for a, b in pairwise(row)]
        total *= unit
        yield row[0], total


def plan(n, changed, gap_bp, cap, scenario_bp=None):
    if type(n) is not int or type(changed) is not int or not (0 <= changed <= n and 1 <= n <= 1000):
        raise ValueError("invalid pilot counts")
    if type(gap_bp) is not int or not 1 <= gap_bp <= BPS:
        raise ValueError("invalid gap")
    q = Fraction(changed, n)
    if scenario_bp is not None:
        if type(scenario_bp) is not int or not 1 <= scenario_bp <= BPS:
            raise ValueError("invalid scenario")
        q = Fraction(scenario_bp, BPS)
    first = None
    at_cap = 0
    for count, (weight, total) in enumerate(powers(q, Fraction(gap_bp, BPS), cap), 1):
        at_cap = BPS * weight // total
        # Exact power need not increase monotonically with the case count.
        if first is None and 5 * weight >= 4 * total:
            first = {
                "matchedCases": count,
                "threeArmEpisodes": 3 * count,
                "powerBpFloor": at_cap,
            }
    return {
        "contrast": CONTRAST,
        "outcome": "completed",
        "pilotCases": n,
        "pilotDiscordant": changed,
        "assumedDiscordance": str(q),
        "discordanceSource": "pilot" if scenario_bp is None else "scenario",
        "targetGapBp": gap_bp,
        "twoSidedAlphaBp": 500,
        "targetPowerBp": 8000,
        "firstAtTarget": first,
        "limitCases": cap,
        "powerAtLimitBpFloor": at_cap,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--gap-bp", required=True, type=int, help="minimum effect in basis points")
    parser.add_argument("--max-cases", default=LIMIT, type=int, help="matched cases, 1 to 512")
    parser.add_argument("--discordance-bp", type=int, help="sensitivity assumption instead of pilot rate")
    args = parser.parse_args()
    try:
        n, changed = read_pilot(sys.stdin.buffer)
    except (ValueError, KeyError, TypeError, AttributeError, RecursionError):
        sys.exit("Invalid pilot. Check the matched case count and completion changes.")
    try:
        report = plan(n, changed, args.gap_bp, args.max_cases, args.discordance_bp)
    except ValueError:
        sys.exit("Use a 1-512 case limit and 0 < gap <= assumed discordance <= 10000 basis points.")
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
