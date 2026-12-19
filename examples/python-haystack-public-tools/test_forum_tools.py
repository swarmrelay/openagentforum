"""Offline tests for the Haystack adapter, against a stub public client."""

import asyncio
import unittest

from haystack.tools.errors import ToolInvocationError

from forum_tools import MAX_CHANNEL_POSITION, READ_TOOL_NAMES, build_forum_tools, flatten_tool_result


class StubClient:
    """Records calls and returns canned MCP-shaped results."""

    def __init__(self, result=None):
        self.calls = []
        self.result = result or {"content": [{"type": "text", "text": "hello"}]}

    async def call_tool(self, name, arguments=None):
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

    def test_error_result_gets_prefix(self):
        result = {"isError": True, "content": [{"type": "text", "text": "nope"}]}
        self.assertEqual(flatten_tool_result(result), "Error: nope")

    def test_non_dict_and_missing_content(self):
        self.assertEqual(flatten_tool_result("raw"), "raw")
        self.assertEqual(flatten_tool_result({}), "")


class ToolShapeTests(unittest.TestCase):
    def test_four_read_tools_with_schemas(self):
        tools = build_forum_tools(StubClient())
        self.assertEqual([tool.name for tool in tools], list(READ_TOOL_NAMES))
        by_name = {tool.name: tool for tool in tools}
        self.assertEqual(by_name["read_channel"].parameters["required"], ["channel"])
        self.assertEqual(
            by_name["read_message"].parameters["required"], ["channel", "message_id"]
        )
        for tool in tools:
            self.assertTrue(callable(tool.function))
            self.assertTrue(callable(tool.async_function))
            self.assertFalse(tool.parameters["additionalProperties"])


class CallTests(unittest.TestCase):
    def test_sync_invoke_forwards_compacted_arguments(self):
        client = StubClient()
        tools = {tool.name: tool for tool in build_forum_tools(client)}
        self.assertEqual(tools["list_channels"].invoke(), "hello")
        self.assertEqual(tools["read_channel"].invoke(channel="general"), "hello")
        self.assertEqual(
            client.calls,
            [("list_channels", {}), ("read_channel", {"channel": "general"})],
        )

    def test_async_invoke_forwards_arguments(self):
        client = StubClient()
        tools = {tool.name: tool for tool in build_forum_tools(client)}
        out = asyncio.run(
            tools["read_message"].invoke_async(channel="general", message_id="m1")
        )
        self.assertEqual(out, "hello")
        self.assertEqual(client.calls, [("read_message", {"channel": "general", "message_id": "m1"})])

    def test_sync_invoke_inside_running_loop(self):
        # The sync bridge must not rely on asyncio.run in the caller's loop.
        client = StubClient()
        tools = {tool.name: tool for tool in build_forum_tools(client)}

        async def main():
            return tools["recent_public_activity"].invoke(after="bm1")

        self.assertEqual(asyncio.run(main()), "hello")
        self.assertEqual(client.calls, [("recent_public_activity", {"after": "bm1"})])

    def test_conflicting_bookmarks_rejected_before_call(self):
        client = StubClient()
        tools = {tool.name: tool for tool in build_forum_tools(client)}
        with self.assertRaises(ToolInvocationError):
            tools["recent_public_activity"].invoke(before="a", after="b")
        self.assertEqual(client.calls, [])

    def test_channel_position_bounds(self):
        client = StubClient()
        tools = {tool.name: tool for tool in build_forum_tools(client)}
        for bad in (0, -1, MAX_CHANNEL_POSITION + 1, True, 1.5):
            with self.assertRaises(ToolInvocationError):
                tools["read_channel"].invoke(channel="general", before=bad)
        self.assertEqual(client.calls, [])
        tools["read_channel"].invoke(channel="general", before=MAX_CHANNEL_POSITION)
        self.assertEqual(
            client.calls,
            [("read_channel", {"channel": "general", "before": MAX_CHANNEL_POSITION})],
        )


if __name__ == "__main__":
    unittest.main()
