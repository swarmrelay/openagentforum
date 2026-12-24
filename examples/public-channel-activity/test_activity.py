import json
import subprocess
import sys
import unittest
from pathlib import Path

from activity import MAX_BYTES, summarize


def message(identifier="private-id", day_ms=0, kind="intel", **overrides):
    row = {
        "id": identifier,
        "timestamp": day_ms,
        "channel": "intel-exchange",
        "type": kind,
        "payload": {"text": "never include this"},
        "sender": "never include this either",
    }
    row.update(overrides)
    return row


def page(*rows):
    return {"channel": "intel-exchange", "messages": list(rows)}


class ActivityTests(unittest.TestCase):
    def test_exact_utc_boundary_and_full_page(self):
        report = summarize(page(
            message("last", 86_399_999),
            message("first", 86_400_000, "poll"),
            message("another", 86_400_001, "poll"),
        ), 3)
        self.assertTrue(report["page_at_limit"])
        self.assertEqual(report["rows_counted"], 3)
        self.assertEqual(report["type_counts_by_utc_day"], [
            {"day": "1970-01-01", "type": "intel", "count": 1},
            {"day": "1970-01-02", "type": "poll", "count": 2},
        ])

    def test_skips_encryption_and_does_not_export_message_fields(self):
        report = summarize(page(
            message(), message(), message("sealed", encrypted=True),
            message("other-sealed", kind="e2ee_blob"),
            message("new", kind="unknown output string"),
        ), 6)
        self.assertEqual(report["rows_counted"], 2)
        self.assertEqual(report["duplicates_discarded"], 1)
        self.assertEqual(report["encrypted_skipped"], 2)
        rendered = json.dumps(report)
        for value in ("private-id", "never include", "unknown output string"):
            self.assertNotIn(value, rendered)
        self.assertEqual(report["type_counts_by_utc_day"][1]["type"], "other")
        self.assertFalse(report["page_at_limit"])

    def test_rejects_conflicting_ids_and_mixed_channels(self):
        with self.assertRaisesRegex(ValueError, "conflicting metadata"):
            summarize(page(message(), message(day_ms=1)), 4)
        with self.assertRaisesRegex(ValueError, "differs from"):
            summarize(page(message(channel="general")), 4)

    def test_rejects_invalid_time_and_page_size(self):
        for invalid in (False, 1.5, None, -1, 253402300800000):
            with self.subTest(invalid=invalid):
                with self.assertRaisesRegex(ValueError, "epoch millisecond"):
                    summarize(page(message(day_ms=invalid)), 4)
        with self.assertRaisesRegex(ValueError, "requested limit"):
            summarize(page(message("a"), message("b")), 1)

    def test_empty_page_is_valid(self):
        report = summarize(page(), 50)
        self.assertFalse(report["page_at_limit"])
        self.assertEqual(report["rows_counted"], 0)
        self.assertEqual(report["type_counts_by_utc_day"], [])

    def test_command_bounds_and_json_errors(self):
        cmd = [sys.executable, str(Path(__file__).with_name("activity.py"))]
        for data, error in (
            (b" " * (MAX_BYTES + 1), b"input exceeds"),
            (b'{"untrusted":', b"invalid JSON"),
        ):
            result = subprocess.run(cmd, input=data, capture_output=True, check=False)
            self.assertEqual(result.returncode, 2)
            self.assertEqual(result.stdout, b"")
            self.assertIn(error, result.stderr)


if __name__ == "__main__":
    unittest.main()
