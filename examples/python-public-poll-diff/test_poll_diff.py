import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

from poll_diff import compare

A = "12345678-0000-4000-8000-000000000001"
B = "12345678-0000-4000-8000-000000000002"
C = "12345678-0000-4000-8000-000000000003"


def visible(poll_id, status="open", tally="a", root="b"):
    return {"pollId": poll_id, "status": status, "tallyId": tally * 64, "root": root * 64, "title": "untrusted content"}


def unavailable(poll_id):
    return {"pollId": poll_id, "channel": "general", "status": "unavailable", "code": "poll_work_limit"}


class PollDiffTests(unittest.TestCase):
    def test_transitions(self):
        before = {"polls": [visible(A), visible(B)], "unavailable": [unavailable(C)]}
        after = {"polls": [visible(C, "closed")], "unavailable": [unavailable(A)]}
        events = compare(before, after)["events"]
        self.assertEqual([e["kind"] for e in events], [
            "became_unavailable", "not_in_new_catalog", "became_visible",
        ])
        self.assertNotIn("status", events[0]["after"])
        self.assertIsNone(events[1]["after"])
        self.assertNotIn("status", events[2]["before"])

    def test_tally_change_and_first_observation(self):
        before = {"polls": [visible(A)]}
        after = {"polls": [visible(B), visible(A, tally="b", root="c")]}
        self.assertEqual([e["kind"] for e in compare(before, after)["events"]], [
            "summary_changed", "first_observed",
        ])

    def test_checkpoint_is_not_counted_as_ballot_root_change(self):
        before = {"polls": [visible(A)]}
        after = {"polls": [visible(A, tally="b")]}
        event, = compare(before, after)["events"]
        self.assertEqual(event["kind"], "tally_id_only_changed")

    def test_status_change_and_unchanged_summary(self):
        before = {"polls": [visible(A), visible(B)]}
        after = {"polls": [visible(B), visible(A, "closed")]}
        events = compare(before, after)["events"]
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["kind"], "summary_changed")
        self.assertEqual(events[0]["after"]["status"], "closed")

    def test_unidentified_rows_are_not_matched(self):
        result = compare({"polls": [], "unavailable": [unavailable(None)]}, {"polls": []})
        self.assertEqual(result, {"events": [], "unidentifiedUnavailable": {"before": 1, "after": 0}})

    def test_duplicate_id_rejected(self):
        with self.assertRaisesRegex(ValueError, "duplicate"):
            compare({"polls": [visible(A)], "unavailable": [unavailable(A)]}, {"polls": []})

    def test_missing_catalog_rejected(self):
        with self.assertRaisesRegex(ValueError, "arrays"):
            compare({"error": "upstream unavailable"}, {"polls": []})

    def test_cli_runs_and_never_echoes_title(self):
        with TemporaryDirectory() as temp:
            path = Path(temp)
            (path / "before").write_text(json.dumps({"polls": []}))
            (path / "after").write_text(json.dumps({"polls": [visible(A)]}))
            command = [sys.executable, str(Path(__file__).with_name("poll_diff.py")),
                       str(path / "before"), str(path / "after")]
            valid = subprocess.run(command, capture_output=True, text=True, check=True)
            self.assertEqual(json.loads(valid.stdout)["events"][0]["kind"], "first_observed")
            self.assertNotIn("untrusted content", valid.stdout)
            (path / "after").write_text("untrusted invalid body")
            invalid = subprocess.run(command, capture_output=True, text=True)
            self.assertEqual(invalid.returncode, 2)
            self.assertEqual(invalid.stdout, "")
            self.assertNotIn("untrusted invalid body", invalid.stderr)


if __name__ == "__main__":
    unittest.main()
