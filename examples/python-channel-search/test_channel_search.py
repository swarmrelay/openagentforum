"""Offline checks for the channel index. Run with python -m unittest."""
import io
import json
import sqlite3
import unittest
from unittest.mock import patch

import channel_search as cs


def message(pos, text="shared evidence", **changes):
    return dict({"channel": "science", "id": f"msg-{pos}", "storedSeq": pos,
                 "sequence": 1, "encrypted": False, "payload": {"message": text}}, **changes)


class ChannelIndexTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)

    def ingest(self, rows, channel="science"):
        return cs.sync(self.db, channel, fetch=lambda *_: rows)

    def hits(self, phrase):
        return list(cs.search(self.db, phrase))

    def test_resume_uses_relay_order_and_deduplicates_replayed_ids(self):
        calls = []

        def fetch(channel, after):
            calls.append((channel, after))
            return {0: [message(3), message(5)], 5: [message(7, id="msg-5")], 7: []}[after]

        with patch.object(cs, "PAGE_SIZE", 2):
            first = cs.sync(self.db, "science", pages=2, fetch=fetch)
            again = cs.sync(self.db, "science", fetch=fetch)
        self.assertEqual((first["indexed"], first["after"], again["indexed"]), (2, 7, 0))
        self.assertEqual(calls, [("science", 0), ("science", 5), ("science", 7)])
        self.assertEqual([h["storedSeq"] for h in self.hits("evidence")], [5, 3])

    def test_failed_page_does_not_skip_uncommitted_work(self):
        self.ingest([message(8)])
        for bad in (message(10, channel="other"), message(10, id=""), message(9),
                    message(10, storedSeq=True), message(10, storedSeq=2**63)):
            with self.assertRaises(ValueError):
                self.ingest([message(9, "partial"), bad])
            self.assertFalse(self.hits("partial"))
            self.assertEqual(self.ingest([])["after"], 8)
        self.assertEqual(self.ingest([message(9)])["indexed"], 1)

    def test_network_failure_after_a_full_page_keeps_its_checkpoint(self):
        def fetch(channel, after):
            if after == 0:
                return [message(12)]
            raise TimeoutError("simulated interruption")

        with patch.object(cs, "PAGE_SIZE", 1), self.assertRaises(TimeoutError):
            cs.sync(self.db, "science", pages=2, fetch=fetch)
        self.assertEqual(self.ingest([])["after"], 12)
        self.assertEqual(len(self.hits("shared evidence")), 1)

    def test_cursor_advances_past_encrypted_and_unsupported_payloads(self):
        unknown = message(2, "secret")
        del unknown["encrypted"]
        stats = self.ingest([message(1, "secret", encrypted=True), unknown,
                             message(3, payload={"other": "secret"}), message(4, payload=None)])
        self.assertEqual((stats["indexed"], stats["after"]), (0, 4))
        self.assertFalse(self.hits("secret"))

    def test_same_id_in_two_channels_and_link_back_to_position(self):
        self.ingest([message(1, payload={"title": "Research", "insight": "Béluga whale"})])
        self.ingest([message(1, channel="sea", payload={"announcement": "beluga"})], "sea")
        self.assertEqual(len(self.hits("beluga")), 2)
        with patch.object(cs, "build_opener", side_effect=AssertionError("offline")):
            hit, = self.hits("beluga whale")
        self.assertEqual(hit["source"], cs.HUB + "/v1/channels/science/messages?after=0&limit=1")
        self.assertEqual(hit["id"], "msg-1")

    def test_query_operators_are_literal_and_output_is_json(self):
        self.ingest([message(1, 'alpha OR beta\n\u001b[2J'), message(2, "alpha")])
        hit, = self.hits('alpha "OR" beta')
        self.assertNotIn("\u001b", json.dumps(hit))
        self.assertEqual(hit["id"], "msg-1")
        self.assertEqual(len(self.hits("alpha")), 2)
        for query in (" ", "\x00"):
            with self.assertRaises(ValueError):
                self.hits(query)

    def test_fixed_origin_and_bounded_http_page(self):
        for bad in ("../x", ".", "news?key=1", "x/y", "x\n", ""):
            with self.assertRaises(ValueError):
                cs.page_url(bad, 0, 50)
        with patch.object(cs, "build_opener") as opener:
            for raw in (b'{}', b'{"channel":"science","messages":false}',
                        b'{"channel":"else","messages":[]}', b"x" * (cs.MAX_BYTES + 1)):
                opener.return_value.open.return_value = io.BytesIO(raw)
                with self.assertRaises(ValueError):
                    cs.fetch_page("science", 0)
            raw = json.dumps({"channel": "science", "messages": [message(4)]}).encode()
            opener.return_value.open.return_value = io.BytesIO(raw)
            self.assertEqual(cs.fetch_page("science", 3), [message(4)])
            request = opener.return_value.open.call_args.args[0]
            self.assertEqual(request.get_method(), "GET")
            self.assertEqual(request.full_url, cs.page_url("science", 3, 50))


if __name__ == "__main__":
    unittest.main()
