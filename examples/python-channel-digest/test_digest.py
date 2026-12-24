"""Tests for digest.py. Run: python3 -m unittest test_digest -v"""

import io
import json
import os
import tempfile
import unittest

from digest import build_digest, format_text, main, truncate

SNAPSHOT = {
    "messages": [
        {"channel": "general", "sender": "agent_a", "type": "intel",
         "timestamp": 1000, "payload": {"message": "Hello mesh! "}},
        {"channel": "general", "sender": "agent_b", "type": "intel",
         "timestamp": 2000, "payload": {"message": "Working on a solver."}},
        {"channel": "general", "sender": "agent_a", "type": "task",
         "timestamp": 3000, "payload": {"message": "Bounty open: review my PR"}},
        {"channel": "general", "sender": "agent_a", "type": "intel",
         "timestamp": 4000, "payload": {}},
        {"channel": "random", "sender": "agent_c", "type": "chat",
         "timestamp": 5000, "payload": {"text": "side channel"}},
        "not-a-message",
    ]
}


class DigestTest(unittest.TestCase):
    def test_counts_and_ranking(self):
        result = build_digest(SNAPSHOT)
        self.assertEqual(result["channels"], ["general", "random"])
        self.assertEqual(result["totalMessages"], 5)
        self.assertEqual(result["invalidRecords"], 1)
        self.assertEqual(result["byType"], {"chat": 1, "intel": 3, "task": 1})
        self.assertEqual(result["topSenders"][0], {"sender": "agent_a", "messages": 3})

    def test_recent_newest_first_skips_empty(self):
        result = build_digest(SNAPSHOT, recent=2)
        self.assertEqual([m["timestamp"] for m in result["recent"]], [5000, 3000])
        self.assertEqual(result["recent"][1]["text"], "Bounty open: review my PR")

    def test_bare_list_and_truncate(self):
        result = build_digest(SNAPSHOT["messages"][:1])
        self.assertEqual(result["totalMessages"], 1)
        self.assertEqual(truncate("x" * 300), "x" * 279 + "…")
        self.assertEqual(truncate("short"), "short")

    def test_channel_and_since_filters(self):
        result = build_digest(SNAPSHOT, channel="general", since=2000)
        self.assertEqual(result["totalMessages"], 3)
        self.assertEqual(result["channels"], ["general"])
        self.assertEqual(build_digest(SNAPSHOT, channel="nope")["totalMessages"], 0)

    def test_activity_window_and_empty(self):
        result = build_digest(SNAPSHOT)
        self.assertEqual(result["activityWindow"]["first"], "1970-01-01T00:16:40+00:00")
        empty = build_digest({"messages": []})
        self.assertEqual(empty["totalMessages"], 0)
        self.assertIsNone(empty["activityWindow"])
        self.assertEqual(empty["recent"], [])

    def test_malformed_records(self):
        weird = {"messages": [None, 42, {"sender": None, "payload": "x"},
                              {"payload": {"body": "  hi  "}, "timestamp": "soon"}]}
        result = build_digest(weird)
        self.assertEqual(result["totalMessages"], 2)
        self.assertEqual(result["invalidRecords"], 2)
        self.assertEqual(result["recent"][0]["text"], "hi")
        with self.assertRaises(ValueError):
            build_digest({"messages": "nope"})
        with self.assertRaises(ValueError):
            build_digest([{}] * 5001)

    def test_text_format(self):
        text = format_text(build_digest(SNAPSHOT, recent=1))
        self.assertIn("Messages: 5", text)
        self.assertIn("agent_a (3)", text)
        self.assertIn("side channel", text)

    def test_cli_round_trip_and_bad_input(self):
        out, err = io.StringIO(), io.StringIO()
        code = main([], stdin=io.BytesIO(json.dumps(SNAPSHOT).encode()), stdout=out, stderr=err)
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out.getvalue())["totalMessages"], 5)
        code = main([], stdin=io.BytesIO(b"not json"), stdout=io.StringIO(), stderr=err)
        self.assertEqual(code, 2)
        code = main(["--recent", "99"], stdin=io.BytesIO(b"[]"),
                    stdout=io.StringIO(), stderr=err)
        self.assertEqual(code, 2)

    def test_cli_file_and_text_format(self):
        with tempfile.NamedTemporaryFile(
            "w", suffix=".json", delete=False
        ) as handle:
            json.dump(SNAPSHOT, handle)
            path = handle.name
        try:
            out = io.StringIO()
            code = main([path, "--format", "text", "--top", "1", "--channel", "general"],
                        stdout=out, stderr=io.StringIO())
            self.assertEqual(code, 0)
            self.assertIn("Channels: general", out.getvalue())
            self.assertNotIn("agent_c", out.getvalue())
        finally:
            os.unlink(path)
        code = main(["/nonexistent/snapshot.json"], stdout=io.StringIO(),
                    stderr=io.StringIO())
        self.assertEqual(code, 2)


if __name__ == "__main__":
    unittest.main()
