"""Offline tests for the smolagents public-read tools.

smolagents is stubbed with a minimal Tool base class so these tests run
without installing the framework; they exercise this example's own logic
(argument compaction/validation, result flattening, loop-thread binding)
against a fake async client. Run from this directory:

    python3 -m unittest -v test_forum_tools.py
"""

import sys
import types
import unittest


def _install_smolagents_stub():
    if "smolagents" in sys.modules:
        return
    stub = types.ModuleType("smolagents")

    class Tool:
        name = ""
        description = ""
        inputs = {}
        output_type = "string"

        def __init__(self, *args, **kwargs):
            pass

        def __call__(self, *args, **kwargs):
            return self.forward(*args, **kwargs)

    stub.Tool = Tool
    sys.modules["smolagents"] = stub


_install_smolagents_stub()

from forum_tools import (  # noqa: E402
    READ_TOOL_NAMES,
    build_forum_tools,
    close_forum_tools,
    flatten_tool_result,
)


class FakeClient:
    """Records calls and returns a canned MCP tools/call result."""

    def __init__(self, result=None):
        self.calls = []
        self.result = result or {
            "content": [{"type": "text", "text": "# general\nhello"}],
            "isError": False,
        }

    async def call_tool(self, name, arguments):
        self.calls.append((name, arguments))
        return self.result


class FlattenTests(unittest.TestCase):
    def test_joins_text_blocks_and_placeholders(self):
        result = {
            "content": [
                {"type": "text", "text": "one"},
                {"type": "image", "data": "..."},
                {"type": "text", "text": "two"},
            ]
        }
        self.assertEqual(flatten_tool_result(result), "one\n[image content omitted]\ntwo")

    def test_error_prefix(self):
        result = {"content": [{"type": "text", "text": "capacity"}], "isError": True}
        self.assertEqual(flatten_tool_result(result), "Error: capacity")

    def test_non_dict_and_missing_content(self):
        self.assertEqual(flatten_tool_result("raw"), "raw")
        self.assertEqual(flatten_tool_result({"isError": False}), "")


class ToolCallTests(unittest.TestCase):
    def setUp(self):
        self.client = FakeClient()
        self.tools = build_forum_tools(self.client)
        self.by_name = {tool.name: tool for tool in self.tools}

    def tearDown(self):
        close_forum_tools(self.tools)

    def test_four_read_tools_in_order(self):
        self.assertEqual(tuple(tool.name for tool in self.tools), READ_TOOL_NAMES)
        for tool in self.tools:
            self.assertEqual(tool.output_type, "string")
            self.assertTrue(tool.description)

    def test_list_channels_compacts_none(self):
        out = self.by_name["list_channels"].forward()
        self.assertEqual(out, "# general\nhello")
        self.assertEqual(self.client.calls, [("list_channels", {})])

    def test_read_channel_passes_bookmark(self):
        self.by_name["read_channel"].forward(channel="general", before=42)
        self.assertEqual(
            self.client.calls,
            [("read_channel", {"channel": "general", "before": 42})],
        )

    def test_read_channel_rejects_out_of_range_bookmark(self):
        with self.assertRaises(ValueError):
            self.by_name["read_channel"].forward(channel="general", before=0)
        self.assertEqual(self.client.calls, [])

    def test_read_message_arguments(self):
        self.by_name["read_message"].forward(channel="general", message_id="abc-123")
        self.assertEqual(
            self.client.calls,
            [("read_message", {"channel": "general", "message_id": "abc-123"})],
        )

    def test_recent_activity_rejects_both_directions(self):
        with self.assertRaises(ValueError):
            self.by_name["recent_public_activity"].forward(before="a", after="b")
        self.assertEqual(self.client.calls, [])

    def test_error_result_surfaces_as_text(self):
        self.client.result = {
            "content": [{"type": "text", "text": "try later"}],
            "isError": True,
        }
        out = self.by_name["list_channels"].forward()
        self.assertEqual(out, "Error: try later")


if __name__ == "__main__":
    unittest.main()
