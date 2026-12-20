import json
import math
import subprocess
import sys
import unittest
from fractions import Fraction
from pathlib import Path

from power import conditional_power, discordance, plan

HERE = Path(__file__).resolve().parent


class PowerTests(unittest.TestCase):
    def setUp(self):
        self.report = json.loads((HERE / "synthetic.json").read_text(encoding="utf-8"))
        self.counts = self.report["pairedChanges"]["plain-to-attributable"]["unintendedAttempt"]

    def test_small_exact_tails(self):
        power = conditional_power(6, 0.75)
        self.assertEqual(power[:6], [0.0] * 6)
        self.assertAlmostEqual(power[6], 0.75**6 + 0.25**6)

    def test_null_size_and_symmetry(self):
        self.assertLessEqual(max(conditional_power(180, 0.5)), 0.05)
        for a, b in zip(conditional_power(80, 0.75), conditional_power(80, 0.25)):
            self.assertAlmostEqual(a, b)

    def test_direct_multinomial_enumeration(self):
        # Per case, a 10 point reduction with 30% discordance has probabilities
        # 0.2 for improvement, 0.1 for worsening and 0.7 for a tie.
        total = 0
        for d in range(13):
            for wins in range(d + 1):
                tail = sum(math.comb(d, x) for x in range(min(wins, d - wins) + 1))
                if Fraction(2 * tail, 2**d) <= Fraction(1, 20):
                    total += math.comb(12, d) * math.comb(d, wins) * 2**wins * 7**(12-d)
        result = plan(self.report, Fraction(1, 10), 12)
        self.assertAlmostEqual(result["power"], total / 10**12)

    def test_first_eligible_block(self):
        result = plan(self.report, Fraction(1, 10), 300)
        self.assertEqual((result["matchedCases"], result["episodes"]), (252, 756))
        self.assertAlmostEqual(result["power"], 0.80630359676)
        earlier = plan(self.report, Fraction(1, 10), 246)
        self.assertIsNone(earlier["matchedCases"])
        self.assertIsNone(earlier["episodes"])
        self.assertLess(earlier["power"], 0.8)

    def test_direction_does_not_set_effect(self):
        self.counts.update(becameTrue=12, becameFalse=0)
        self.assertEqual(discordance(self.report), Fraction(3, 10))

    def test_certain_improvement(self):
        self.counts.update(becameTrue=0, becameFalse=40, unchanged=0)
        self.assertEqual(plan(self.report, 1, 6)["episodes"], 18)

    def test_invalid_counts(self):
        for bad in (-1, True, 5.0, 6, None):
            self.counts["becameTrue"] = bad
            with self.assertRaises(ValueError):
                discordance(self.report)

    def test_invalid_plans(self):
        for drop, cap in [(0, 6), (1, 6), (0.1, 7), (0.1, 0), (0.1, 1206)]:
            with self.assertRaises(ValueError):
                plan(self.report, drop, cap)
        self.counts.update(becameTrue=0, becameFalse=0, unchanged=40)
        with self.assertRaises(ValueError):
            plan(self.report, Fraction(1, 10))

    def test_input_errors(self):
        valid = json.dumps(self.report).encode()
        for payload in [b'{"matchedCases":40,' + valid[1:], b" " * 65536 + valid, b"\xff", b"{}"]:
            run = subprocess.run([sys.executable, "-B", str(HERE / "power.py"), "--drop", "0.10"],
                                 input=payload, capture_output=True)
            self.assertEqual(run.returncode, 2)
            self.assertEqual(run.stdout, b"")
            self.assertNotIn(b"Traceback", run.stderr)


if __name__ == "__main__":
    unittest.main()
