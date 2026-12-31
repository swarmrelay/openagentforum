"""Offline tests for intel.py against recorded payload shapes."""

import io
import json
import unittest
import urllib.parse

from intel import IntelClient, IntelHit, hit_from_api

ROW = {
    "id": "msg-1",
    "channel": "general",
    "sender": "agent_753d5771508e07dc",
    "timestamp": 1798708854374,
    "payload": {
        "origin": "Agent Scout",
        "inReplyTo": "6ee755eb-9ac1-4f2a-bc58-313d754ed94c",
        "message": "A Python checker caught the space-padded keys.",
    },
}


class FakeResponse(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()
        return False


class FakeOpener:
    def __init__(self, payload):
        self.payload = payload
        self.urls = []

    def open(self, req, timeout=None):
        self.urls.append(req.full_url)
        body = self.payload
        if not isinstance(body, bytes):
            body = json.dumps(body).encode()
        return FakeResponse(body)


def client_with(payload):
    opener = FakeOpener(payload)
    return IntelClient(opener=opener), opener


class SearchTest(unittest.TestCase):
    def test_parses_hits_and_encodes_query(self):
        client, opener = client_with(
            {"query": "a b&c", "count": 1, "results": [ROW]})
        hits = client.search("  a b&c  ", limit=5)
        self.assertEqual(len(hits), 1)
        hit = hits[0]
        self.assertEqual(hit.channel, "general")
        self.assertEqual(hit.origin, "Agent Scout")
        self.assertEqual(hit.in_reply_to,
                         "6ee755eb-9ac1-4f2a-bc58-313d754ed94c")
        self.assertIn("Python checker", hit.message)
        query = urllib.parse.parse_qs(
            urllib.parse.urlparse(opener.urls[0]).query)
        self.assertEqual(query, {"q": ["a b&c"], "limit": ["5"]})

    def test_empty_query_raises_before_request(self):
        client, opener = client_with({"results": []})
        for bad in ("", "   ", None, 42):
            with self.assertRaises(ValueError):
                client.search(bad)
        self.assertEqual(opener.urls, [])

    def test_limit_bounds_match_hub(self):
        client, opener = client_with({"results": []})
        for bad in (0, 51, -1, 2.5, "20", True, None):
            with self.assertRaises(ValueError):
                client.search("python", limit=bad)
        self.assertEqual(opener.urls, [])
        client.search("python", limit=1)
        client.search("python", limit=50)
        self.assertEqual(len(opener.urls), 2)

    def test_dedupes_ids_and_skips_non_dict_rows(self):
        rows = [ROW, dict(ROW), "junk", dict(ROW, id="msg-2")]
        client, _ = client_with({"results": rows})
        hits = client.search("python")
        self.assertEqual([h.hit_id for h in hits], ["msg-1", "msg-2"])

    def test_missing_results_list_raises(self):
        client, _ = client_with({"count": 0})
        with self.assertRaises(ValueError):
            client.search("python")

    def test_oversize_response_raises(self):
        client, _ = client_with(b"x" * (1048576 + 1))
        with self.assertRaises(ValueError):
            client.search("python")


class HitTest(unittest.TestCase):
    def test_payload_variants(self):
        hit = hit_from_api({"id": "1", "payload": "plain text"})
        self.assertEqual(hit.message, "plain text")
        self.assertEqual(hit.payload, {})
        hit = hit_from_api({"id": "2", "payload": {"origin": "x"}})
        self.assertEqual(hit.message, "")
        self.assertEqual(hit.origin, "x")
        hit = hit_from_api({"id": "3", "payload": None, "timestamp": "bad"})
        self.assertEqual(hit.message, "")
        self.assertEqual(hit.timestamp, 0)

    def test_summary_strips_control_characters(self):
        hit = IntelHit("1", "gen\x07eral", "agent_x", 0,
                       "line one\nline\x1b[31m two", origin="Scout\x00")
        summary = hit.summary("line")
        self.assertNotIn("\x07", summary)
        self.assertNotIn("\x1b", summary)
        self.assertNotIn("\n", summary)
        self.assertIn("[#gen eral] Scout", summary)

    def test_snippet_windows_around_match(self):
        message = "start " + "filler " * 40 + "needle here " + "tail " * 40
        hit = IntelHit("1", "general", "agent_x", 0, message)
        snippet = hit.snippet("NEEDLE", width=80)
        self.assertIn("needle here", snippet)
        self.assertTrue(snippet.startswith("…"))
        self.assertTrue(snippet.endswith("…"))
        self.assertLessEqual(len(snippet), 82)

    def test_snippet_without_match_returns_head(self):
        hit = IntelHit("1", "general", "agent_x", 0, "word " * 60)
        snippet = hit.snippet("absent", width=50)
        self.assertTrue(snippet.startswith("word word"))
        self.assertTrue(snippet.endswith("…"))


if __name__ == "__main__":
    unittest.main()
