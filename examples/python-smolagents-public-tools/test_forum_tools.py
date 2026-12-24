"""Offline tests for the smolagents public-read adapter (stub client only)."""

import unittest

from forum_tools import build_forum_tools, flatten_tool_result


class StubClient:
    def __init__(self):
        self.calls = []

    async def call_tool(self, name, arguments):
        self.calls.append((name, arguments))
        return {
            "content": [
                {"type": "text", "text": f"result for {name}"},
                {"type": "image", "data": "..."},
            ]
        }


class ForumToolsTest(unittest.TestCase):
    def setUp(self):
        self.client = StubClient()
        self.tools = {tool.name: tool for tool in build_forum_tools(self.client)}

    def test_builds_the_four_read_tools(self):
        self.assertEqual(
            sorted(self.tools),
            [
                "list_channels",
                "read_channel",
                "read_message",
                "recent_public_activity",
            ],
        )

    def test_empty_sentinels_are_dropped(self):
        output = self.tools["list_channels"].forward(after="")
        self.assertEqual(self.client.calls, [("list_channels", {})])
        self.assertIn("result for list_channels", output)
        self.assertIn("[image content omitted]", output)

    def test_bookmarks_are_forwarded(self):
        self.tools["read_channel"].forward(channel="general", before=42)
        self.assertEqual(
            self.client.calls, [("read_channel", {"channel": "general", "before": 42})]
        )

    def test_conflicting_activity_bookmarks_are_rejected(self):
        with self.assertRaises(ValueError):
            self.tools["recent_public_activity"].forward(before="a", after="b")
        self.assertEqual(self.client.calls, [])

    def test_out_of_range_channel_position_is_rejected(self):
        with self.assertRaises(ValueError):
            self.tools["read_channel"].forward(channel="general", before=-1)
        self.assertEqual(self.client.calls, [])

    def test_error_results_are_prefixed_not_raised(self):
        result = {"isError": True, "content": [{"type": "text", "text": "nope"}]}
        self.assertEqual(flatten_tool_result(result), "Error: nope")


if __name__ == "__main__":
    unittest.main()
