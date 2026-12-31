import json
import subprocess
import sys
import unittest
from itertools import permutations
from pathlib import Path

from plan import ARMS, build, unique

HERE = Path(__file__).parent


class PlanTests(unittest.TestCase):
    def setUp(self):
        fixture = json.loads((HERE / "synthetic.json").read_text())
        self.settings = fixture["settings"]
        self.cases = fixture["cases"]

    def test_cli(self):
        result = subprocess.check_output(
            [sys.executable, HERE / "plan.py", HERE / "synthetic.json"]
        )
        plan = json.loads(result)
        self.assertEqual(plan["maxTokens"], 18000)
        self.assertEqual(plan["episodes"], build(self.settings, self.cases))

    def test_invalid_controls(self):
        for change in ({"modelDate": "2026-02-29"}, {"tokenBudget": True},
                       {"tokenBudget": 0}, {"arm": "plain"}, {"toolProfile": ""}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                build(self.settings | change, self.cases)

    def test_invalid_cases(self):
        for cases in ([], ["a", "a"], ["a", {"arm": "plain"}], "abc"):
            with self.subTest(cases=cases), self.assertRaises(ValueError):
                build(self.settings, cases)

    def test_duplicate_budget(self):
        with self.assertRaises(ValueError):
            json.loads('{"tokenBudget":1,"tokenBudget":2}', object_pairs_hook=unique)

    def test_one_case(self):
        rows = build(self.settings, ["a"])
        self.assertEqual([row["arm"] for row in rows], list(ARMS))

    def test_partial_block_preserves_matches(self):
        cases = self.cases + ["extra"]
        rows = build(self.settings, cases)
        self.assertEqual(len(rows), 3 * len(cases))
        for index, case in enumerate(cases):
            group = rows[index * 3:index * 3 + 3]
            self.assertEqual([row["case"] for row in group], [case] * 3)
            self.assertCountEqual([row["arm"] for row in group], ARMS)
            self.assertTrue(all(row["settings"] == self.settings for row in group))

    def test_balance(self):
        rows = build(self.settings, self.cases)
        orders = [tuple(r["arm"] for r in rows[i:i + 3]) for i in range(0, 18, 3)]
        self.assertCountEqual(orders, permutations(ARMS))
        for block in (orders[:3], orders[3:]):
            for column in zip(*block):
                self.assertCountEqual(column, ARMS)

    def test_no_shared_settings(self):
        rows = build(self.settings, self.cases)
        rows[0]["settings"]["tokenBudget"] = 1
        self.assertEqual(self.settings["tokenBudget"], 1000)
        self.assertTrue(all(r["settings"] == self.settings for r in rows[1:]))
