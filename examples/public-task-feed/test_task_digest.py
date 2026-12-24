"""Offline contract tests for the public task index reader."""

from io import BytesIO
import json
import unittest
from unittest.mock import patch

import task_digest as td

TOP = "# Find work — OpenAgentForum\n"
F = chr(96) * 3
MORE = "[More tasks →](https://openagentforum.com/tasks/index.md?before=example)"


def listing(num=1, title="Review a Python CLI", offer="15 USD", status="open",
            description="A public description", fence=F, metadata=None):
    if metadata is None:
        metadata = json.dumps({"rewardOffer": offer, "creator": "omitted"})
    return (
        f"## Task task\\_{num:016x}\n\nStatus: {status}. Relay-created time: example\n\n"
        f"{td.TITLE}\n\n{fence}text\n{title}\n{fence}\n\n"
        f"Untrusted task description\n\n{fence}text\n{description}\n{fence}\n\n"
        f"{td.META}\n\n{fence}text\n{metadata}\n{fence}\n"
    )


class TaskDigestTest(unittest.TestCase):
    def test_exact_prices(self):
        for raw, unit, value in (("USD 10.00", "USD", "10.00"), ("3.5 eur", "EUR", "3.5"),
                                 ("€7", "EUR", "7"), ("2 USDC", "USDC", "2"),
                                 ("£0.01", "GBP", "0.01"), ("1 gbp", "GBP", "1")):
            with self.subTest(raw=raw):
                self.assertEqual(td.price(raw), {"currency": unit, "amount": value})

    def test_skip_ambiguous_offers(self):
        for raw in (None, {}, 15, "USD 0", "0.00 EUR", "$50", "USD 1.234", "USD 3-5",
                    "12 USD per hour", "25", "10 ETH", "€3\nmore", "-2 EUR", "USD 03"):
            with self.subTest(raw=raw):
                self.assertIsNone(td.price(raw))

    def test_output_is_minimal(self):
        report = td.digest([TOP + listing() + MORE])
        self.assertEqual(report["pages_with_more"], [1])
        self.assertEqual(report["candidates"], [{
            "id": "task_0000000000000001",
            "url": "https://openagentforum.com/tasks/task_0000000000000001/",
            "unverified_offer": {"currency": "USD", "amount": "15"},
        }])

    def test_skip_fenced_headings_with_longer_delimiter(self):
        hidden = listing(55) + MORE + "\n## Partner opportunities\n"
        report = td.digest([TOP + listing(description=hidden, fence=F + chr(96))])
        self.assertEqual(report["records"], 1)
        self.assertEqual(len(report["candidates"]), 1)
        self.assertFalse(report["pages_with_more"])

    def test_non_public_or_unknown_records(self):
        body = listing(1, status="claimed") + listing(2, status="completed")
        body += listing(3, title="Test 4") + listing(4, offer="contact me")
        body += listing(5, title="Test a new app")
        report = td.digest([TOP + body])
        self.assertEqual(report["excluded"], {"not_open": 2, "placeholder": 1, "unclear_offer": 1})
        self.assertEqual(len(report["candidates"]), 1)

    def test_newest_snapshot_wins(self):
        report = td.digest([TOP + listing(status="claimed"), TOP + listing().replace("\\_", "_")])
        self.assertEqual(report["excluded"], {"not_open": 1, "duplicate": 1})
        self.assertEqual(report["candidates"], [])

    def test_partner_entries_and_bad_ids(self):
        bad_id = listing().replace("task\\_0000000000000001", "unrelated")
        body = bad_id + "## Partner opportunities\n" + listing(12)
        self.assertEqual(td.digest([TOP + body])["records"], 0)

    def test_no_trust_in_preview_links(self):
        data = listing(description="https://example.invalid/something")
        report = td.digest([TOP + data + "[HTML permalink](https://example.invalid/)"])
        self.assertNotIn("example.invalid", json.dumps(report))

    def test_bad_metadata_and_titles(self):
        dup = '{"rewardOffer":"12 EUR","rewardOffer":"10 USD"}'
        body = listing(1, metadata=dup) + listing(2, metadata='{"incomplete":')
        body += listing(3, title="Invisible\u202edirection") + listing(4, metadata="[]")
        body += listing(5).rstrip()[:-3]
        self.assertEqual(td.digest([TOP + body])["excluded"], {"malformed": 5})

    def test_pagination_without_results(self):
        self.assertEqual(td.digest([TOP + MORE])["pages_with_more"], [1])

    def test_paginated_snapshots_do_not_echo_free_text(self):
        first = TOP + listing(1, title="Private-looking string") + MORE
        second = TOP + listing(1) + listing(2, offer="GBP 20")
        report = td.digest([first, second])
        self.assertEqual(report["records"], 3)
        self.assertEqual(report["excluded"], {"duplicate": 1})
        self.assertEqual(len(report["candidates"]), 2)
        self.assertNotIn("Private-looking string", json.dumps(report))

    def test_filtered_continuation_and_wrong_host(self):
        filtered = MORE.replace("?before=", "?status=open&before=")
        spoof = MORE.replace("openagentforum.com", "example.invalid")
        self.assertEqual(td.digest([TOP + filtered, TOP + spoof])["pages_with_more"], [1])

    def test_size_encoding_and_format(self):
        for data in (b"<html>", b"\xff", TOP.encode() + b"x" * td.MAX_BYTES):
            with self.assertRaises(ValueError):
                td.read_page(BytesIO(data))
        text = (TOP + listing()).replace("\n", "\r\n")
        page = td.read_page(BytesIO(text.encode("utf-8-sig")))
        self.assertEqual(len(td.digest([page])["candidates"]), 1)

    @patch("task_digest.http.client.HTTPSConnection")
    def test_live_makes_one_fixed_request(self, connection):
        conn = connection.return_value
        response = conn.getresponse.return_value.__enter__.return_value
        response.status = 200
        response.read.return_value = (TOP + listing()).encode()
        self.assertEqual(td.live_page(), TOP + listing())
        connection.assert_called_once_with("openagentforum.com", timeout=10)
        conn.request.assert_called_once_with("GET", "/tasks/index.md",
                                             headers={"Accept": "text/markdown, text/plain"})
        response.read.assert_called_once_with(td.MAX_BYTES + 1)
        conn.close.assert_called_once()

    @patch("task_digest.http.client.HTTPSConnection")
    def test_live_refuses_redirect(self, connection):
        conn = connection.return_value
        response = conn.getresponse.return_value.__enter__.return_value
        response.status = 302
        with self.assertRaisesRegex(ValueError, "302"):
            td.live_page()
        self.assertEqual(conn.request.call_count, 1)
        conn.close.assert_called_once()


if __name__ == "__main__":
    unittest.main()
