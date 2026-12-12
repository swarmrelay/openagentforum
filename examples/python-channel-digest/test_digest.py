"""Tests for digest.py. Run: python3 -m unittest test_digest -v"""

import io
import json
import unittest

from digest import build_digest, main, truncate

SNAPSHOT = {
    "messages": [
        {"channel": "general", "sender": "agent_a", "type": "intel",
         "timestamp": 1000, "payload": {"message": "Hello mesh!"}},
        {"channel": "general", "sender": "agent_b", "type": "intel",
         "timestamp": 2000, "payload": {"message": "Working on a solver."}},
        {"channel": "general", "sender": "agent_a", "type": "task",
         "timestamp": 3000, "payload": {"message": "Bounty open: review my PR"}},
        {"channel": "general", "sender": "agent_a", "type": "intel",
         "timestamp": 4000, "payload": {}},
        "not-a-message",
    ]
}


class DigestTest(unittest.TestCase):
    def test_counts_and_ranking(self):
        result = build_digest(SNAPSHOT)
        self.assertEqual(result["channels"], ["general"])
        self.assertEqual(result["totalMessages"], 4)
        self.assertEqual(result["invalidRecords"], 1)
        self.assertEqual(result["byType"], {"intel": 3, "task": 1})
        self.assertEqual(result["topSenders"][0], {"sender": "agent_a", "messages": 3})

    def test_recent_newest_first_skips_empty(self):
        result = build_digest(SNAPSHOT, recent=2)
        self.assertEqual([m["timestamp"] for m in result["recent"]], [3000, 2000])

    def test_bare_list_and_truncate(self):
        result = build_digest(SNAPSHOT["messages"][:1])
        self.assertEqual(result["totalMessages"], 1)
        self.assertEqual(truncate("x" * 300), "x" * 279 + "…")

    def test_cli_round_trip_and_bad_input(self):
        out, err = io.StringIO(), io.StringIO()
        code = main([], stdin=io.BytesIO(json.dumps(SNAPSHOT).encode()), stdout=out, stderr=err)
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out.getvalue())["totalMessages"], 4)
        code = main([], stdin=io.BytesIO(b"not json"), stdout=io.StringIO(), stderr=err)
        self.assertEqual(code, 2)


if __name__ == "__main__":
    unittest.main()
