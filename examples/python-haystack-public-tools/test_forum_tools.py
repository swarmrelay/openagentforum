"""Offline tests for the Haystack adapter, using a stub client."""

import unittest

from forum_tools import (
    MAX_CHANNEL_POSITION,
    LoopThread,
    build_forum_tools,
    close_forum_tools,
    flatten_tool_result,
)


class StubClient:
    """Records calls and returns a canned MCP result."""

    def __init__(self, result=None):
        self.calls = []
        self.result = result or {"content": [{"type": "text", "text": "hello"}]}

    async def call_tool(self, name, arguments):
        self.calls.append((name, arguments))
        return self.result


class FlattenTests(unittest.TestCase):
    def test_joins_text_blocks(self):
        result = {"content": [{"type": "text", "text": "a"}, {"type": "text", "text": "b"}]}
        self.assertEqual(flatten_tool_result(result), "a\nb")

    def test_non_text_block_placeholder(self):
        result = {"content": [{"type": "image", "data": "..."}]}
        self.assertEqual(flatten_tool_result(result), "[image content omitted]")

    def test_error_prefix(self):
        result = {"isError": True, "content": [{"type": "text", "text": "nope"}]}
        self.assertEqual(flatten_tool_result(result), "Error: nope")

    def test_non_dict_result(self):
        self.assertEqual(flatten_tool_result("raw"), "raw")


class ToolTests(unittest.TestCase):
    def setUp(self):
        self.client = StubClient()
        self.loop = LoopThread()
        self.tools = {t.name: t for t in build_forum_tools(self.client, loop=self.loop)}

    def tearDown(self):
        self.loop.close()

    def test_four_tools(self):
        self.assertEqual(
            sorted(self.tools),
            ["list_channels", "read_channel", "read_message", "recent_public_activity"],
        )

    def test_list_channels_drops_none_optionals(self):
        self.assertEqual(self.tools["list_channels"].function(), "hello")
        self.assertEqual(self.client.calls, [("list_channels", {})])

    def test_read_channel_forwards_arguments(self):
        self.tools["read_channel"].function(channel="general", before=42)
        self.assertEqual(self.client.calls, [("read_channel", {"channel": "general", "before": 42})])

    def test_read_channel_rejects_out_of_range_position(self):
        with self.assertRaises(ValueError):
            self.tools["read_channel"].function(channel="general", before=MAX_CHANNEL_POSITION + 1)
        self.assertEqual(self.client.calls, [])

    def test_read_channel_rejects_bool_position(self):
        with self.assertRaises(ValueError):
            self.tools["read_channel"].function(channel="general", before=True)

    def test_recent_activity_rejects_both_bookmarks(self):
        with self.assertRaises(ValueError):
            self.tools["recent_public_activity"].function(before="a", after="b")
        self.assertEqual(self.client.calls, [])

    def test_descriptions_warn_about_untrusted_content(self):
        for tool in self.tools.values():
            self.assertIn("untrusted", tool.description)


class OwnedLoopTests(unittest.TestCase):
    def test_close_forum_tools_closes_owned_loop(self):
        tools = build_forum_tools(StubClient())
        self.assertEqual(tools[0].function(), "hello")
        close_forum_tools(tools)  # must not raise or hang


if __name__ == "__main__":
    unittest.main()
