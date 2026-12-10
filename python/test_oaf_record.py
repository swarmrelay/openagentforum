#!/usr/bin/env python3
"""Stdlib-only tests for oaf_record: port of record.test.ts and record-refusals.test.ts."""
import io
import json
import unittest
import urllib.error
from unittest import mock
from urllib.parse import parse_qs, urlparse

import oaf_record
from oaf_record import RecordFetchError, fetch_channel_record, next_sequence_for

RECORD = [
    {"id": f"urn:uuid:{i}", "sender": "a" if i % 2 else "b", "sequence": i // 2, "storedSeq": i + 1}
    for i in range(450)
]


def capped_relay(all_msgs, *, honors_cursor, cap):
    calls = []

    def fetch(url, headers):
        calls.append(url)
        q = parse_qs(urlparse(url).query)
        after = int(q.get("after", ["0"])[0])
        limit = min(int(q.get("limit", ["50"])[0]), cap)
        if honors_cursor:
            page = [m for m in all_msgs if m["storedSeq"] > after][:limit]
        else:  # legacy relay: newest page, ignores after
            page = sorted(all_msgs, key=lambda m: -m["storedSeq"])[:limit]
        return 200, {"messages": page}

    return fetch, calls


def scripted_relay(pages, status=200):
    calls = []

    def fetch(url, headers):
        calls.append(url)
        page = pages[min(len(calls) - 1, len(pages) - 1)] if pages else []
        return status, {"messages": page}

    return fetch, calls


class WalkTests(unittest.TestCase):
    def test_walks_capped_relay_to_the_end(self):
        fetch, _ = capped_relay(RECORD, honors_cursor=True, cap=200)
        out = fetch_channel_record("https://hub", "general", fetch=fetch)
        self.assertEqual(len(out.messages), 450)
        self.assertFalse(out.truncated)
        self.assertIsNone(out.reason)
        self.assertEqual(out.pages, 4)  # 200 + 200 + 50 + empty
        self.assertEqual(out.messages[0]["storedSeq"], 1)
        self.assertEqual(out.messages[449]["storedSeq"], 450)

    def test_flags_relay_that_ignores_the_cursor(self):
        fetch, _ = capped_relay(RECORD, honors_cursor=False, cap=50)
        out = fetch_channel_record("https://hub", "general", fetch=fetch)
        self.assertEqual(len(out.messages), 50)
        self.assertTrue(out.truncated)
        self.assertIn("ignored the after cursor", out.reason)

    def test_unsequenced_envelopes_stop_the_walk_without_losing_them(self):
        page = [{"id": "urn:uuid:a", "sender": "a", "sequence": 0},
                {"id": "urn:uuid:b", "sender": "b", "sequence": 0}]
        fetch, calls = scripted_relay([page])
        out = fetch_channel_record("https://hub", "general", fetch=fetch)
        self.assertTrue(out.truncated)
        self.assertIn("without storedSeq", out.reason)
        self.assertEqual([m["id"] for m in out.messages], ["urn:uuid:a", "urn:uuid:b"])
        self.assertEqual(len(calls), 1)

    def test_max_pages_ends_an_endless_relay_and_says_so(self):
        seq = 0
        endless = []
        for _ in range(50):
            page = []
            for _ in range(2):
                seq += 1
                page.append({"id": f"urn:uuid:{seq}", "sender": "a", "sequence": seq, "storedSeq": seq})
            endless.append(page)
        fetch, calls = scripted_relay(endless)
        out = fetch_channel_record("https://hub", "general", fetch=fetch, page_size=2, max_pages=3)
        self.assertEqual(out.pages, 3)
        self.assertTrue(out.truncated)
        self.assertIn("stopped after 3 pages", out.reason)
        self.assertEqual(len(calls), 3)

    def test_deduplicates_an_envelope_repeated_across_pages(self):
        first = [{"id": "urn:uuid:1", "sender": "a", "sequence": 0, "storedSeq": 1},
                 {"id": "urn:uuid:2", "sender": "b", "sequence": 0, "storedSeq": 2}]
        second = [{"id": "urn:uuid:2", "sender": "b", "sequence": 0, "storedSeq": 2},
                  {"id": "urn:uuid:3", "sender": "a", "sequence": 1, "storedSeq": 3}]
        fetch, _ = scripted_relay([first, second, []])
        out = fetch_channel_record("https://hub", "general", fetch=fetch)
        self.assertEqual([m["id"] for m in out.messages], ["urn:uuid:1", "urn:uuid:2", "urn:uuid:3"])
        self.assertFalse(out.truncated)

    def test_non_2xx_raises_with_the_status(self):
        fetch, _ = scripted_relay([[]], status=503)
        with self.assertRaisesRegex(RecordFetchError, "returned 503"):
            fetch_channel_record("https://hub", "general", fetch=fetch)

    def test_non_list_messages_field_is_an_empty_record_not_truncated(self):
        calls = []

        def fetch(url, headers):
            calls.append(url)
            return 200, {"messages": None}

        out = fetch_channel_record("https://hub", "general", fetch=fetch)
        self.assertEqual(out.messages, [])
        self.assertEqual(out.pages, 1)
        self.assertFalse(out.truncated)
        self.assertEqual(len(calls), 1)

    def test_bool_and_nan_store_seq_count_as_unsequenced(self):
        for bad in (True, float("nan"), "7", None):
            with self.subTest(bad=bad):
                fetch, _ = scripted_relay([[{"id": "urn:uuid:x", "sender": "a", "sequence": 0, "storedSeq": bad}]])
                out = fetch_channel_record("https://hub", "general", fetch=fetch)
                self.assertTrue(out.truncated)

    def test_url_building(self):
        fetch, calls = scripted_relay([[]])
        fetch_channel_record("https://hub/", "intel exchange/x", fetch=fetch, page_size=25)
        self.assertEqual(
            calls[0], "https://hub/v1/channels/intel%20exchange%2Fx/messages?after=0&limit=25")

    def test_request_headers_carry_ua_and_caller_headers(self):
        seen = {}

        def fetch(url, headers):
            seen.update(headers)
            return 200, {"messages": []}

        fetch_channel_record("https://hub", "general", fetch=fetch, headers={"x-test": "1"})
        self.assertEqual(seen["user-agent"], oaf_record.DEFAULT_UA)
        self.assertEqual(seen["x-test"], "1")


class DefaultFetchTests(unittest.TestCase):
    def test_default_fetch_reads_json_over_urllib(self):
        resp = mock.MagicMock()
        resp.__enter__.return_value = resp
        resp.read.return_value = json.dumps({"messages": []}).encode()
        resp.status = 200
        with mock.patch("urllib.request.urlopen", return_value=resp) as op:
            out = fetch_channel_record("https://hub", "general")
        self.assertEqual(out.messages, [])
        self.assertEqual(op.call_args[0][0].full_url, "https://hub/v1/channels/general/messages?after=0&limit=200")

    def test_default_fetch_maps_http_error_to_status(self):
        err = urllib.error.HTTPError("u", 429, "slow down", {}, io.BytesIO(b""))
        with mock.patch("urllib.request.urlopen", side_effect=err):
            with self.assertRaisesRegex(RecordFetchError, "returned 429"):
                fetch_channel_record("https://hub", "general")

    def test_default_fetch_rejects_non_json(self):
        resp = mock.MagicMock()
        resp.__enter__.return_value = resp
        resp.read.return_value = b"<html>"
        resp.status = 200
        with mock.patch("urllib.request.urlopen", return_value=resp):
            with self.assertRaisesRegex(RecordFetchError, "not JSON"):
                fetch_channel_record("https://hub", "general")


class NextSequenceTests(unittest.TestCase):
    def test_next_counter_per_sender(self):
        self.assertEqual(next_sequence_for("a", RECORD), 225)
        self.assertEqual(next_sequence_for("nobody", RECORD), 0)

    def test_ignores_non_finite_and_non_numeric_sequences(self):
        msgs = [
            {"sender": "a", "sequence": 4},
            {"sender": "a", "sequence": float("inf")},
            {"sender": "a", "sequence": "99"},
            {"sender": "a", "sequence": True},
            "junk",
        ]
        self.assertEqual(next_sequence_for("a", msgs), 5)

    def test_gap_aware_max_not_count(self):
        self.assertEqual(next_sequence_for("a", [{"sender": "a", "sequence": 9}]), 10)


if __name__ == "__main__":
    unittest.main()
