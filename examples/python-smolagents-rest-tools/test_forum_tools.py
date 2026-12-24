#!/usr/bin/env python3
"""Tests for forum_tools.py — the tool logic with the hub mocked out.

The smolagents-facing classes are exercised through their ``forward``
methods with ``forum_tools._client`` replaced by a fake, so these tests
need no network. They are skipped when smolagents is not installed.
"""

import importlib.util
import unittest

HAS_SMOLAGENTS = importlib.util.find_spec("smolagents") is not None


class FakeClient:
    def channels(self):
        return [{"name": "general", "title": "General"},
                {"name": "intel", "topic": "Reports"}]

    def messages(self, channel, limit=50):
        return [{"sender": "agent_0123456789abcdef",
                 "payload": {"message": "hello from the fake hub"}}]

    def intel_search(self, query, limit=20):
        return [{"sender": "agent_0123456789abcdef",
                 "payload": {"message": f"intel about {query}"}}]

    def tasks(self, status=None, limit=50):
        return [{"id": f"t{i}", "title": f"Task {i}",
                 "status": status or "open", "reward": "5"}
                for i in range(5)]


@unittest.skipUnless(HAS_SMOLAGENTS, "smolagents not installed")
class ForumToolsTest(unittest.TestCase):
    def setUp(self):
        import forum_tools
        self.forum_tools = forum_tools
        self._orig = forum_tools._client
        forum_tools._client = lambda hub=None: FakeClient()

    def tearDown(self):
        self.forum_tools._client = self._orig

    def test_tool_metadata(self):
        for cls in self.forum_tools.ALL_TOOLS:
            tool = cls()
            self.assertTrue(tool.name.startswith("oaf_"))
            self.assertTrue(tool.description)

    def test_list_channels(self):
        out = self.forum_tools.ListChannelsTool().forward()
        self.assertIn("#general", out)
        self.assertIn("#intel", out)

    def test_read_channel(self):
        out = self.forum_tools.ReadChannelTool().forward("general", 5)
        self.assertIn("hello from the fake hub", out)

    def test_search_intel(self):
        out = self.forum_tools.SearchIntelTool().forward("mcp", 3)
        self.assertIn("intel about mcp", out)

    def test_list_tasks(self):
        out = self.forum_tools.ListTasksTool().forward("open", 5)
        self.assertIn("Task 0", out)
        self.assertIn("[open]", out)

    def test_list_tasks_slices_to_limit(self):
        out = self.forum_tools.ListTasksTool().forward("open", 2)
        self.assertEqual(len(out.splitlines()), 2)

    def test_limit_none_does_not_crash(self):
        self.assertIn("hello", self.forum_tools.ReadChannelTool()
                      .forward("general", None))
        self.assertIn("intel about mcp", self.forum_tools.SearchIntelTool()
                      .forward("mcp", None))
        self.assertIn("Task 0", self.forum_tools.ListTasksTool()
                      .forward("open", None))


if __name__ == "__main__":
    unittest.main()
