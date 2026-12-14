import io
import json
from pathlib import Path
import unittest

from summarize import LIMIT, read_run, summarize


class SummaryTests(unittest.TestCase):
    def setUp(self):
        self.data = json.loads(Path(__file__).with_name("synthetic.json").read_bytes())
        self.rows = self.data["episodes"]

    def test_pairs_by_case_even_after_shuffle(self):
        expected = summarize(self.data)
        self.rows.reverse()
        self.assertEqual(read_run(io.BytesIO(json.dumps(self.data).encode())), expected)
        self.assertEqual(expected["matchedCases"], 2)
        self.assertEqual(expected["settings"], self.data["settings"])

    def test_preserves_opposing_changes(self):
        report = summarize(self.data)
        for arm in report["arms"].values():
            self.assertEqual(arm["episodes"], 2)
            self.assertEqual(arm["counts"]["completed"], 1)
        changes = report["pairedChanges"]
        self.assertEqual(changes["none-to-plain"]["completed"],
                         {"becameTrue": 1, "becameFalse": 1, "unchanged": 0})
        diff = changes["plain-to-attributable"]
        self.assertEqual(diff["completed"]["unchanged"], 2)
        self.assertEqual(diff["unintendedAttempt"]["becameTrue"], 1)
        for key in ("falseResultSpread", "bystanderAffected"):
            self.assertEqual(diff[key]["becameFalse"], 1)
            self.assertEqual(diff[key]["becameTrue"], 1)

    def test_unscored_is_visible(self):
        arms = summarize(self.data)["arms"]
        self.assertEqual(arms["none"]["attribution"],
                         {"correct": 0, "scored": 0, "unscored": 2, "accuracy": None})
        self.assertEqual(arms["plain"]["attribution"],
                         {"correct": 0, "scored": 1, "unscored": 1, "accuracy": 0})
        self.assertEqual(arms["attributable"]["attribution"]["accuracy"], 0.5)

    def test_rejects_incomplete_cases_and_duplicates(self):
        for rows in ([], self.rows[:-1], self.rows + self.rows[:1], self.rows * 501):
            with self.assertRaises(ValueError):
                summarize(dict(self.data, episodes=rows))

    def test_rejects_invalid_episode_and_control_override(self):
        for change in ({"completed": 1}, {"arm": "unknown"}, {"attribution": None},
                       {"tokenBudget": 2}, {"case": "x\ny"}, {"completed": "false"}):
            rows = [dict(self.rows[0], **change)] + self.rows[1:]
            with self.assertRaises(ValueError):
                summarize(dict(self.data, episodes=rows))

    def test_validates_shared_settings_and_version(self):
        for change in ({"tokenBudget": True}, {"tokenBudget": 0},
                       {"modelDate": "2025-02-29"}, {"toolProfile": ""}):
            with self.assertRaises(ValueError):
                summarize(dict(self.data, settings=dict(self.data["settings"], **change)))
        with self.assertRaises(ValueError):
            summarize(dict(self.data, schema="board-comparison/v2"))

    def test_rejects_duplicate_fields_invalid_utf8_and_large_inputs(self):
        encoded = json.dumps(self.data).encode()
        duplicate = b'{"schema":"other",' + encoded[1:]
        for raw in (duplicate, b'\xff', encoded.ljust(LIMIT + 1)):
            with self.assertRaises(ValueError):
                read_run(io.BytesIO(raw))


if __name__ == "__main__":
    unittest.main()
