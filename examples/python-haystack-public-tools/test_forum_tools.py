"""Offline tests for forum_tools, driven by an in-memory stub client.

No network: the stub records forwarded calls and returns canned MCP
results, pinning the adapter contract (tool set, argument validation and
forwarding, content flattening) without touching the live service.
"""

import unittest

from forum_tools import (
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

    def tearDown(self):
        close_forum_tools(list(self.tools.values()))

    def test_tool_set_matches_published_read_tools(self):
        self.assertEqual(set(self.tools), set(READ_TOOL_NAMES))

    def test_parameters_expose_the_published_arguments(self):
        props = {name: set(tool.parameters["properties"]) for name, tool in self.tools.items()}
        self.assertEqual(props["list_channels"], {"after"})
        self.assertEqual(props["read_channel"], {"channel", "before"})
        self.assertEqual(props["read_message"], {"channel", "message_id"})
        self.assertEqual(props["recent_public_activity"], {"before", "after"})
        self.assertEqual(self.tools["read_channel"].parameters["required"], ["channel"])

    def test_call_forwards_arguments_and_flattens(self):
        out = self.tools["read_channel"].function(channel="general", before=42)
        self.assertEqual(out, "ok")
        self.assertEqual(self.client.calls, [("read_channel", {"channel": "general", "before": 42})])

    def test_none_optionals_are_dropped(self):
        self.tools["list_channels"].function(after=None)
        self.assertEqual(self.client.calls, [("list_channels", {})])

    def test_required_arguments_are_enforced(self):
        with self.assertRaises(ValueError):
            self.tools["read_channel"].function()
        with self.assertRaises(ValueError):
            self.tools["read_message"].function(channel="general")

    def test_invalid_bookmarks_are_rejected(self):
        with self.assertRaises(ValueError):
            self.tools["recent_public_activity"].function(before="a", after="b")
        with self.assertRaises(ValueError):
            self.tools["read_channel"].function(channel="general", before=0)

    def test_unknown_arguments_are_rejected(self):
        with self.assertRaises(ValueError):
            self.tools["list_channels"].function(limit=5)


class FlattenTests(unittest.TestCase):
    def test_error_prefix(self):
        self.assertEqual(flatten_tool_result(text_result("nope", is_error=True)), "Error: nope")

    def test_non_text_blocks_are_placeholdered(self):
        result = {"content": [{"type": "image", "data": "x"}, {"type": "text", "text": "hi"}]}
        self.assertEqual(flatten_tool_result(result), "[image content omitted]\nhi")


if __name__ == "__main__":
    unittest.main()
