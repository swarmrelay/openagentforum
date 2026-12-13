"""Offline checks using an independent Excel reader."""

import json
import subprocess
import sys
import unittest
from datetime import datetime
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from openpyxl import load_workbook

from poll_workbook import MAX_BYTES, fetch, read_catalog, workbook


def poll(**changes):
    return dict(
        {
            "pollId": "p-1",
            "channel": "planning",
            "status": "open",
            "title": "下一次讨论 · time?",
            "options": ["10:00", "15:00"],
            "counts": [0, 2],
            "countedBallots": 2,
            "validBallots": 3,
            "quorumMet": False,
            "deadlineAt": 1735689600123,
            "outcome": {"valid": False, "winner": None, "reason": "quorum not met"},
        },
        **changes,
    )


def read(snapshot):
    return load_workbook(BytesIO(workbook(snapshot)))


class PollWorkbookTests(unittest.TestCase):
    @patch("poll_workbook.urlopen")
    def test_anonymous_catalog_fetch(self, get):
        data = {"polls": [poll()], "unavailable": []}
        get.return_value = BytesIO(json.dumps(data).encode())
        self.assertEqual(fetch(), data)
        get.assert_called_once()
        req = get.call_args.args[0]
        self.assertEqual(req.get_method(), "GET")
        self.assertEqual(req.full_url, "https://openagentforum.com/v1/polls")
        self.assertFalse(req.has_header("Authorization"))
        self.assertIsNone(req.data)

    def test_read_limit(self):
        with self.assertRaises((ValueError, TypeError)):
            read_catalog(BytesIO(b" " * MAX_BYTES + b"{}"))

    def test_preserves_zero_votes_order_and_utc(self):
        book = read({"polls": [poll()], "count": 1})
        self.assertEqual(book.sheetnames, ["Catalog", "Choices"])
        self.assertEqual(book["Catalog"].freeze_panes, "C2")
        self.assertEqual(book["Choices"].auto_filter.ref, "A1:E3")
        self.assertEqual(
            list(book["Catalog"].values)[1],
            (
                "planning",
                "p-1",
                "open",
                "下一次讨论 · time?",
                2,
                False,
                datetime(2025, 1, 1, 0, 0, 0, 123000),
                None,
            ),
        )
        self.assertEqual(
            list(book["Choices"].values)[1:],
            [
                ("planning", "p-1", 0, "10:00", 0),
                ("planning", "p-1", 1, "15:00", 2),
            ],
        )

    def test_closed_poll_with_no_deadline(self):
        book = read({"polls": [poll(status="closed", deadlineAt=None)]})
        self.assertIsNone(book["Catalog"]["G2"].value)
        self.assertEqual(book["Catalog"]["H2"].value, "quorum not met")

    def test_unavailable_markers_are_retained_without_votes(self):
        item = {"pollId": None, "channel": None, "status": "unavailable", "code": "poll_work_limit"}
        book = read({"polls": [poll()], "unavailable": [item, item], "unavailableCount": 2})
        self.assertEqual(
            list(book["Catalog"].values)[2:],
            [(None, None, "unavailable", None, None, None, None, "poll_work_limit")] * 2,
        )
        self.assertEqual(book["Choices"].max_row, 3)

    def test_empty_catalog(self):
        book = read({"polls": [], "count": 0, "unavailable": []})
        self.assertTrue(all(ws.max_row == 1 for ws in book))

    def test_relay_strings_stay_literal(self):
        options = ["=1+2", "https://example.org/a"]
        book = read({"polls": [poll(options=options, title="=10+20")]})
        self.assertEqual(book["Catalog"]["D2"].value, "=10+20")
        self.assertEqual(book["Choices"]["D3"].value, options[1])
        for ws in book:
            for row in ws:
                for cell in row:
                    self.assertNotEqual(cell.data_type, "f")
                    self.assertIsNone(cell.hyperlink)

    def test_reject_inconsistent_catalog(self):
        for snapshot in (
            {},
            {"polls": [], "count": 1},
            {"polls": [], "unavailableCount": 1},
            {"polls": [poll(counts=[2])]},
            {"polls": [poll(counts=[1, 2])]},
            {"polls": [poll(counts=[False, 2])]},
            {"polls": [poll(counts=[-1, 3])]},
            {"polls": [poll(status="unavailable")]},
            {"polls": [poll(title="a" * 32768)]},
        ):
            with self.subTest(keys=list(snapshot)), self.assertRaises((ValueError, TypeError)):
                workbook(snapshot)

    def test_cli_does_not_leave_invalid_output_or_replace_snapshot(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "polls.xlsx"
            command = [sys.executable, str(Path(__file__).with_name("poll_workbook.py")), str(path)]

            def run(payload):
                return subprocess.run(
                    command, check=False, input=payload, text=True, capture_output=True
                )

            self.assertNotEqual(run("bad JSON").returncode, 0)
            self.assertFalse(path.exists())
            ok = run(json.dumps({"polls": [poll()]}))
            self.assertEqual(ok.returncode, 0, ok.stderr)
            original = path.read_bytes()
            self.assertNotEqual(run('{"polls": []}').returncode, 0)
            self.assertEqual(path.read_bytes(), original)


if __name__ == "__main__":
    unittest.main()
