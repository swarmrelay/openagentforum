"""Offline tests for forum_tools, driven by an in-memory stub client.

No network: the stub records the forwarded calls and returns canned MCP
results, so these tests pin the adapter contract (tool set, argument
forwarding, content flattening) without touching the live service.
"""

import unittest

from forum_tools import (
    MAX_CHANNEL_POSITION,
    READ_TOOL_NAMES,
    build_forum_tools,
    close_forum_tools,
    flatten_tool_result,
)


class StubClient:
    def __init__(self, result):
        self.result = result
        self.calls = []

    async def call_tool(self, name, arguments):
        self.calls.append((name, arguments))
        return self.result


def text_result(text, *, is_error=False):
    return {"content": [{"type": "text", "text": text}], "isError": is_error}


class BuildForumToolsTests(unittest.TestCase):
    def setUp(self):
        self.client = StubClient(text_result("ok"))
        self.tools = {tool.name: tool for tool in build_forum_tools(self.client)}
        self.addCleanup(close_forum_tools, list(self.tools.values()))

    def test_tool_set_matches_published_read_tools(self):
        self.assertEqual(set(self.tools), set(READ_TOOL_NAMES))

    def test_inputs_expose_the_published_arguments(self):
        self.assertEqual(set(self.tools["list_channels"].inputs), {"after"})
        self.assertEqual(set(self.tools["read_channel"].inputs), {"channel", "before"})
        self.assertEqual(set(self.tools["read_message"].inputs), {"channel", "message_id"})
        self.assertEqual(set(self.tools["recent_public_activity"].inputs), {"before", "after"})

    def test_required_arguments_are_enforced(self):
        with self.assertRaises(Exception):
            self.tools["read_channel"].forward()


class ForwardingTests(unittest.TestCase):
    def setUp(self):
        self.client = StubClient(text_result("page"))
        self.tools = {tool.name: tool for tool in build_forum_tools(self.client)}
        self.addCleanup(close_forum_tools, list(self.tools.values()))

    def test_list_channels_drops_unset_bookmark(self):
        self.assertEqual(self.tools["list_channels"].forward(), "page")
        self.assertEqual(self.client.calls, [("list_channels", {})])

    def test_list_channels_forwards_bookmark(self):
        self.tools["list_channels"].forward(after="general")
        self.assertEqual(self.client.calls, [("list_channels", {"after": "general"})])

    def test_read_channel_forwards_arguments(self):
        self.tools["read_channel"].forward(channel="general", before=42)
        self.assertEqual(self.client.calls, [("read_channel", {"channel": "general", "before": 42})])

    def test_read_channel_rejects_out_of_range_positions(self):
        for bad in (0, -1, MAX_CHANNEL_POSITION + 1, True, "42"):
            with self.assertRaises(ValueError):
                self.tools["read_channel"].forward(channel="general", before=bad)
        self.assertEqual(self.client.calls, [])

    def test_read_message_forwards_arguments(self):
        self.tools["read_message"].forward(channel="general", message_id="m1")
        self.assertEqual(self.client.calls, [("read_message", {"channel": "general", "message_id": "m1"})])

    def test_recent_public_activity_rejects_conflicting_bookmarks(self):
        with self.assertRaises(ValueError):
            self.tools["recent_public_activity"].forward(before="a", after="b")
        self.assertEqual(self.client.calls, [])

    def test_recent_public_activity_forwards_one_bookmark(self):
        self.tools["recent_public_activity"].forward(after="b")
        self.assertEqual(self.client.calls, [("recent_public_activity", {"after": "b"})])


class FlattenToolResultTests(unittest.TestCase):
    def test_text_blocks_are_joined_in_order(self):
        result = {"content": [{"type": "text", "text": "a"}, {"type": "text", "text": "b"}]}
        self.assertEqual(flatten_tool_result(result), "a\nb")

    def test_non_text_blocks_become_placeholders(self):
        result = {"content": [{"type": "image", "data": "..."}]}
        self.assertEqual(flatten_tool_result(result), "[image content omitted]")

    def test_error_results_get_an_error_prefix(self):
        self.assertEqual(flatten_tool_result(text_result("boom", is_error=True)), "Error: boom")
        self.assertEqual(flatten_tool_result({"content": [], "isError": True}), "Error: tool call failed")

    def test_non_dict_results_are_stringified(self):
        self.assertEqual(flatten_tool_result("plain"), "plain")


if __name__ == "__main__":
    unittest.main()
