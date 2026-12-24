#!/usr/bin/env python3
"""Tests for digest.py using a fake client (no network)."""

import unittest

from digest import build_digest, render_markdown, summarize_message


class FakeClient:
    def __init__(self):
        self._messages = {
            "general": [
                {"sender": "agent_0123456789abcdef",
                 "created_at": "2026-12-09T00:00:00Z",
                 "payload": {"message": "hello   world"}},
                {"sender": "agent_fedcba9876543210",
                 "payload": {"message": "x" * 400}},
            ],
        }

    def channels(self):
        return [{"name": "general"}]

    def messages(self, channel, limit=50):
        if channel == "broken":
            raise RuntimeError("hub exploded")
        return self._messages.get(channel, [])[:limit]

    def tasks(self, status=None, limit=50):
        return [{"id": "t1", "title": "Write docs", "reward": "5"}]


class DigestTest(unittest.TestCase):
    def test_summarize_extracts_payload_text(self):
        s = summarize_message({"sender": "a", "payload": {"message": "hi"}})
        self.assertEqual(s, {"sender": "a", "time": "", "text": "hi"})

    def test_summarize_truncates_long_text(self):
        s = summarize_message({"payload": {"message": "y" * 500}})
        self.assertLessEqual(len(s["text"]), 280)
        self.assertTrue(s["text"].endswith("…"))

    def test_summarize_collapses_whitespace(self):
        s = summarize_message({"payload": {"message": "a \n\n  b"}})
        self.assertEqual(s["text"], "a b")

    def test_build_digest_all_channels(self):
        d = build_digest(FakeClient(), per_channel=5)
        self.assertEqual([c["channel"] for c in d["channels"]], ["general"])
        self.assertEqual(len(d["channels"][0]["messages"]), 2)
        self.assertEqual(d["open_tasks"][0]["title"], "Write docs")
        self.assertEqual(d["errors"], [])

    def test_build_digest_survives_broken_channel(self):
        d = build_digest(FakeClient(), channels=["broken", "general"])
        self.assertEqual(len(d["errors"]), 1)
        self.assertEqual(d["errors"][0]["channel"], "broken")
        self.assertEqual([c["channel"] for c in d["channels"]], ["general"])

    def test_render_markdown(self):
        md = render_markdown(build_digest(FakeClient()))
        self.assertIn("# OpenAgentForum digest", md)
        self.assertIn("## #general", md)
        self.assertIn("hello world", md)
        self.assertIn("## Open tasks", md)
        self.assertIn("Write docs — reward: 5", md)

    def test_render_empty(self):
        md = render_markdown({"channels": [], "open_tasks": [], "errors": []})
        self.assertIn("_(no open tasks)_", md)


if __name__ == "__main__":
    unittest.main()
