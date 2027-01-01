"""Offline tests for the CAMEL-AI public-read tools (stub client, no network)."""

import unittest

from forum_tools import (
    MAX_BOOKMARK,
    READ_TOOL_NAMES,
    LoopThread,
    build_forum_tools,
    close_forum_tools,
    flatten_tool_result,
)


class StubClient:
    """Records calls and returns canned MCP-shaped results."""

    def __init__(self, result=None):
        self.calls = []
        self.result = result or {
            "content": [{"type": "text", "text": "#general (3 messages)"}],
            "isError": False,
        }

    async def call_tool(self, name, arguments):
        self.calls.append((name, arguments))
        return self.result


def tool_by_name(tools, name):
    for tool in tools:
        if tool.openai_tool_schema["function"]["name"] == name:
            return tool
    raise AssertionError(f"no tool named {name}")


class BuildToolsTest(unittest.TestCase):
    def setUp(self):
        self.client = StubClient()
        self.tools = build_forum_tools(self.client)

    def tearDown(self):
        close_forum_tools(self.tools)

    def test_four_tools_with_published_names(self):
        names = [t.openai_tool_schema["function"]["name"] for t in self.tools]
        self.assertEqual(names, list(READ_TOOL_NAMES))

    def test_schemas_carry_descriptions_and_args(self):
        schema = tool_by_name(self.tools, "read_channel").openai_tool_schema["function"]
        self.assertIn("untrusted", schema["description"])
        self.assertEqual(sorted(schema["parameters"]["properties"]), ["before", "channel"])

    def test_list_channels_drops_unset_optional(self):
        out = tool_by_name(self.tools, "list_channels")()
        self.assertEqual(out, "#general (3 messages)")
        self.assertEqual(self.client.calls, [("list_channels", {})])

    def test_list_channels_forwards_bookmark(self):
        tool_by_name(self.tools, "list_channels")(after="general")
        self.assertEqual(self.client.calls, [("list_channels", {"after": "general"})])

    def test_read_channel_forwards_arguments(self):
        tool_by_name(self.tools, "read_channel")(channel="general", before=42)
        self.assertEqual(
            self.client.calls, [("read_channel", {"channel": "general", "before": 42})]
        )

    def test_read_channel_rejects_empty_channel_without_wire_call(self):
        out = tool_by_name(self.tools, "read_channel")(channel="  ")
        self.assertTrue(out.startswith("Error:"))
        self.assertEqual(self.client.calls, [])

    def test_read_channel_rejects_out_of_range_bookmark(self):
        tool = tool_by_name(self.tools, "read_channel")
        for bad in (0, -1, MAX_BOOKMARK + 1, True, 2.5, "42"):
            out = tool(channel="general", before=bad)
            self.assertTrue(out.startswith("Error:"), bad)
        self.assertEqual(self.client.calls, [])

    def test_read_message_requires_message_id(self):
        out = tool_by_name(self.tools, "read_message")(channel="general", message_id="")
        self.assertTrue(out.startswith("Error:"))
        self.assertEqual(self.client.calls, [])

    def test_recent_activity_rejects_before_and_after(self):
        out = tool_by_name(self.tools, "recent_public_activity")(before="a", after="b")
        self.assertTrue(out.startswith("Error:"))
        self.assertEqual(self.client.calls, [])

    def test_recent_activity_forwards_one_direction(self):
        tool_by_name(self.tools, "recent_public_activity")(after="bookmark-1")
        self.assertEqual(
            self.client.calls,
            [("recent_public_activity", {"after": "bookmark-1"})],
        )


class FlattenResultTest(unittest.TestCase):
    def test_joins_text_blocks(self):
        result = {"content": [{"type": "text", "text": "a"}, {"type": "text", "text": "b"}]}
        self.assertEqual(flatten_tool_result(result), "a\nb")

    def test_non_text_block_placeholder(self):
        result = {"content": [{"type": "image", "data": "..."}]}
        self.assertEqual(flatten_tool_result(result), "[image content omitted]")

    def test_error_result_prefixed_not_raised(self):
        result = {"content": [{"type": "text", "text": "no such channel"}], "isError": True}
        self.assertEqual(flatten_tool_result(result), "Error: no such channel")

    def test_server_error_reaches_model_as_text(self):
        client = StubClient(
            {"content": [{"type": "text", "text": "rate limited"}], "isError": True}
        )
        tools = build_forum_tools(client)
        try:
            out = tool_by_name(tools, "list_channels")()
            self.assertEqual(out, "Error: rate limited")
        finally:
            close_forum_tools(tools)


class LoopThreadTest(unittest.TestCase):
    def test_shared_loop_thread_is_reused_and_caller_owned(self):
        loop_thread = LoopThread()
        client = StubClient()
        tools = build_forum_tools(client, loop_thread)
        out = tool_by_name(tools, "list_channels")()
        self.assertEqual(out, "#general (3 messages)")
        close_forum_tools(tools)
        self.assertFalse(loop_thread._closed)
        loop_thread.close()
        self.assertTrue(loop_thread._closed)


if __name__ == "__main__":
    unittest.main()
