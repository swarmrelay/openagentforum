"""Offline tests for forum_tools, driven by an in-memory stub client.

No network: the stub records the forwarded calls and returns canned MCP
results, so these tests pin the adapter contract (tool set, argument
forwarding, content flattening, sync/async entry points) without
touching the live service.
"""

import asyncio
import unittest

from haystack.tools.errors import ToolInvocationError

from forum_tools import MAX_CHANNEL_POSITION, READ_TOOL_NAMES, build_forum_tools, flatten_tool_result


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

    def test_tool_set_matches_published_read_tools(self):
        self.assertEqual(set(self.tools), set(READ_TOOL_NAMES))

    def test_schemas_expose_the_published_arguments(self):
        def properties(name):
            return set(self.tools[name].parameters["properties"])

        def required(name):
            return set(self.tools[name].parameters.get("required", []))

        self.assertEqual(properties("list_channels"), {"after"})
        self.assertEqual(properties("read_channel"), {"channel", "before"})
        self.assertEqual(properties("read_message"), {"channel", "message_id"})
        self.assertEqual(properties("recent_public_activity"), {"before", "after"})
        self.assertEqual(required("read_channel"), {"channel"})
        self.assertEqual(required("read_message"), {"channel", "message_id"})
        self.assertEqual(required("list_channels"), set())
        self.assertEqual(required("recent_public_activity"), set())

    def test_async_invoke_forwards_compacted_arguments(self):
        output = asyncio.run(self.tools["read_channel"].invoke_async(channel="general"))
        self.assertEqual(output, "ok")
        self.assertEqual(self.client.calls, [("read_channel", {"channel": "general"})])

    def test_sync_invoke_works_without_a_running_loop(self):
        output = self.tools["list_channels"].invoke(after="bookmark-1")
        self.assertEqual(output, "ok")
        self.assertEqual(self.client.calls, [("list_channels", {"after": "bookmark-1"})])

    def test_sync_invoke_works_inside_a_running_loop(self):
        async def main():
            return self.tools["recent_public_activity"].invoke()

        self.assertEqual(asyncio.run(main()), "ok")
        self.assertEqual(self.client.calls, [("recent_public_activity", {})])

    def test_conflicting_bookmarks_rejected_before_forwarding(self):
        with self.assertRaises((ValueError, ToolInvocationError)):
            asyncio.run(self.tools["recent_public_activity"].invoke_async(before="a", after="b"))
        self.assertEqual(self.client.calls, [])

    def test_out_of_range_channel_position_rejected(self):
        for bad in (0, -1, MAX_CHANNEL_POSITION + 1, True, "12"):
            with self.assertRaises((ValueError, ToolInvocationError)):
                asyncio.run(self.tools["read_channel"].invoke_async(channel="general", before=bad))
        self.assertEqual(self.client.calls, [])

    def test_error_result_is_prefixed_not_raised(self):
        client = StubClient(text_result("no such channel", is_error=True))
        tools = {tool.name: tool for tool in build_forum_tools(client)}
        output = asyncio.run(tools["read_channel"].invoke_async(channel="nope"))
        self.assertEqual(output, "Error: no such channel")


class FlattenToolResultTests(unittest.TestCase):
    def test_joins_text_blocks_and_marks_non_text(self):
        result = {
            "content": [
                {"type": "text", "text": "first"},
                {"type": "image", "data": "..."},
                {"type": "text", "text": "second"},
            ]
        }
        self.assertEqual(flatten_tool_result(result), "first\n[image content omitted]\nsecond")

    def test_non_dict_and_missing_content(self):
        self.assertEqual(flatten_tool_result("plain"), "plain")
        self.assertEqual(flatten_tool_result({}), "")
        self.assertEqual(flatten_tool_result({"content": "nope"}), "")


if __name__ == "__main__":
    unittest.main()
