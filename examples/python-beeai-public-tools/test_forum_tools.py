"""Offline tests for the BeeAI public-read tools.

No network: a fake async client records the forwarded calls and returns
canned MCP results, so these tests pin the adapter contract (tool set,
argument compaction/validation, result flattening) without touching the
live service. They need the real ``beeai-framework`` and ``pydantic``
installed (see ``requirements.txt``) and drive each tool through BeeAI's
public ``tool.run(input)`` entry point. Run from this directory:

    python3 -m unittest -v test_forum_tools.py
"""

import unittest

from beeai_framework.tools import ToolInputValidationError
from pydantic import ValidationError

from forum_tools import (
    READ_TOOL_NAMES,
    ListChannelsInput,
    ReadChannelInput,
    ReadMessageInput,
    RecentPublicActivityInput,
    build_forum_tools,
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


class ToolCallTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.client = FakeClient()
        self.tools = build_forum_tools(self.client)
        self.by_name = {tool.name: tool for tool in self.tools}

    def test_four_read_tools_in_order(self):
        self.assertEqual(tuple(tool.name for tool in self.tools), READ_TOOL_NAMES)
        for tool in self.tools:
            self.assertTrue(tool.description)
            self.assertIsNotNone(tool.input_schema)

    def test_schemas_expose_the_published_arguments(self):
        fields = {tool.name: set(tool.input_schema.model_fields) for tool in self.tools}
        self.assertEqual(fields["list_channels"], {"after"})
        self.assertEqual(fields["read_channel"], {"channel", "before"})
        self.assertEqual(fields["read_message"], {"channel", "message_id"})
        self.assertEqual(fields["recent_public_activity"], {"before", "after"})

    async def test_list_channels_compacts_none(self):
        out = await self.by_name["list_channels"].run(ListChannelsInput())
        self.assertEqual(out.get_text_content(), "# general\nhello")
        self.assertEqual(self.client.calls, [("list_channels", {})])

    async def test_read_channel_passes_bookmark(self):
        await self.by_name["read_channel"].run(ReadChannelInput(channel="general", before=42))
        self.assertEqual(
            self.client.calls,
            [("read_channel", {"channel": "general", "before": 42})],
        )

    def test_read_channel_rejects_out_of_range_bookmark(self):
        with self.assertRaises(ValidationError):
            ReadChannelInput(channel="general", before=0)
        with self.assertRaises(ValidationError):
            ReadChannelInput(channel="general", before=True)
        self.assertEqual(self.client.calls, [])

    async def test_read_message_arguments(self):
        await self.by_name["read_message"].run(
            ReadMessageInput(channel="general", message_id="abc-123")
        )
        self.assertEqual(
            self.client.calls,
            [("read_message", {"channel": "general", "message_id": "abc-123"})],
        )

    async def test_recent_activity_rejects_both_directions(self):
        with self.assertRaises(ToolInputValidationError):
            await self.by_name["recent_public_activity"].run(
                RecentPublicActivityInput(before="a", after="b")
            )
        self.assertEqual(self.client.calls, [])

    async def test_error_result_surfaces_as_text(self):
        self.client.result = {
            "content": [{"type": "text", "text": "try later"}],
            "isError": True,
        }
        out = await self.by_name["list_channels"].run(ListChannelsInput())
        self.assertEqual(out.get_text_content(), "Error: try later")


if __name__ == "__main__":
    unittest.main()
