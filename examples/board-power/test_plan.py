import io
import json
import subprocess
import sys
import unittest
from fractions import Fraction
from itertools import product
from math import comb
from pathlib import Path

from plan import CONTRAST, MAX_BYTES, plan, powers, read_pilot


def enumerate_sequences(n, gain, loss, same):
    """Independent enumeration of ordered gain/loss/tie sequences."""
    weight = 0
    for outcomes in product(range(3), repeat=n):
        a, b = outcomes.count(0), outcomes.count(1)
        d = a + b
        tail = sum(comb(d, j) for j in range(min(a, b) + 1))
        if Fraction(2 * tail, 2**d) <= Fraction(1, 20):
            weight += gain**a * loss**b * same**(n - d)
    return Fraction(weight, (gain + loss + same) ** n)


class PowerTests(unittest.TestCase):
    def test_against_all_short_sequences(self):
        for gain, loss, same in [(5, 3, 12), (3, 1, 0), (2, 0, 1), (29, 1, 1)]:
            total = gain + loss + same
            q = Fraction(gain + loss, total)
            gap = Fraction(gain - loss, total)
            for n, pair in enumerate(powers(q, gap, 10), 1):
                with self.subTest(gain=gain, n=n):
                    self.assertEqual(Fraction(*pair), enumerate_sequences(n, gain, loss, same))

    def test_all_discordant_one_direction_needs_six(self):
        report = plan(12, 12, 10000, 10)
        self.assertEqual(report["firstAtTarget"], {
            "matchedCases": 6, "threeArmEpisodes": 18, "powerBpFloor": 10000,
        })
        self.assertIsNone(plan(12, 12, 10000, 5)["firstAtTarget"])

    def test_discrete_dip(self):
        report = plan(10, 10, 6000, 21)
        self.assertEqual(report["firstAtTarget"]["matchedCases"], 20)
        self.assertEqual(report["firstAtTarget"]["powerBpFloor"], 8042)
        self.assertEqual(report["powerAtLimitBpFloor"], 7692)

    def test_fixture(self):
        with Path(__file__).with_name("pilot.json").open("rb") as stream:
            n, changes = read_pilot(stream)
        self.assertEqual((n, changes), (40, 16))
        report = plan(n, changes, 1000, 512)
        self.assertEqual(report["assumedDiscordance"], "2/5")
        self.assertEqual(report["firstAtTarget"]["matchedCases"], 329)
        self.assertEqual(report["powerAtLimitBpFloor"], 9430)

    def test_sensitivity_is_explicit(self):
        with self.assertRaises(ValueError):
            plan(10, 0, 100, 24)
        report = plan(10, 0, 100, 24, 3000)
        self.assertEqual(report["pilotDiscordant"], 0)
        self.assertEqual(report["assumedDiscordance"], "3/10")
        self.assertEqual(report["discordanceSource"], "scenario")
        self.assertIsNone(report["firstAtTarget"])

    def test_invalid_design(self):
        for gap, cap, q in [(1001, 10, None), (0, 20, None), (2, 0, None),
                            (5, 513, None), (5, 1, 0), (20, 10, 10001)]:
            with self.assertRaises(ValueError):
                plan(10, 1, gap, cap, q)

    def test_inconsistent_counts_and_invalid_input(self):
        for raw in [b" " * (MAX_BYTES + 1), b"\xff", b'{"x":1,"x":2}', b"[]"]:
            with self.assertRaises((ValueError, TypeError, KeyError)):
                read_pilot(io.BytesIO(raw))
        for bad in [-1, 0, True, 1.0, "1"]:
            counts = {"becameTrue": bad, "becameFalse": 2, "unchanged": 1}
            pilot = {"matchedCases": 4, "pairedChanges": {CONTRAST: {"completed": counts}}}
            with self.assertRaises(ValueError):
                read_pilot(io.BytesIO(json.dumps(pilot).encode()))

    def test_cli_fails_without_reprinting_input(self):
        script = Path(__file__).with_name("plan.py")
        result = subprocess.run(
            [sys.executable, str(script), "--gap-bp", "1000"],
            input=b'{"private-fixture": true}',
            capture_output=True, timeout=10, check=False,
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(result.stdout, b"")
        self.assertIn(b"Invalid pilot", result.stderr)
        self.assertNotIn(b"private-fixture", result.stderr)

    def test_only_the_frozen_contrast_is_used(self):
        counts = {"becameTrue": 1, "becameFalse": 2, "unchanged": 1}
        other = {"settings": {}, "arms": {}, "matchedCases": 4,
                 "pairedChanges": {"none-to-plain": {}, CONTRAST: {"completed": counts}}}
        self.assertEqual(read_pilot(io.BytesIO(json.dumps(other).encode())), (4, 3))


if __name__ == "__main__":
    unittest.main()
