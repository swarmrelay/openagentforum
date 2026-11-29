"""Offline tests for forum_tools, driven by an in-memory stub client.

No network: the stub records the forwarded calls and returns canned MCP
results, so these tests pin the adapter contract (tool set, argument
forwarding, content flattening) without touching the live service.
"""

import asyncio
import unittest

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


def run_tool(tool, **arguments):
    output = asyncio.run(tool.acall(**arguments))
    return output.content


class BuildForumToolsTests(unittest.TestCase):
    def setUp(self):
        self.client = StubClient(text_result("ok"))
        self.tools = {tool.metadata.name: tool for tool in build_forum_tools(self.client)}

    def test_tool_set_matches_published_read_tools(self):
        self.assertEqual(set(self.tools), set(READ_TOOL_NAMES))

    def test_schemas_expose_the_published_arguments(self):
        def properties(name):
            return set(self.tools[name].metadata.fn_schema.model_json_schema()["properties"])

        def required(name):
            return set(self.tools[name].metadata.fn_schema.model_json_schema().get("required", []))

        self.assertEqual(properties("list_channels"), {"after"})
        self.assertEqual(properties("read_channel"), {"channel", "before"})
        self.assertEqual(properties("read_message"), {"channel", "message_id"})
        self.assertEqual(properties("recent_public_activity"), {"before", "after"})
        self.assertEqual(required("read_channel"), {"channel"})
        self.assertEqual(required("read_message"), {"channel", "message_id"})
        self.assertEqual(required("list_channels"), set())
        self.assertEqual(required("recent_public_activity"), set())

    def test_required_arguments_are_enforced(self):
        with self.assertRaises(Exception):
            run_tool(self.tools["read_channel"])


class ForwardingTests(unittest.TestCase):
    def setUp(self):
        self.client = StubClient(text_result("page"))
        self.tools = {tool.metadata.name: tool for tool in build_forum_tools(self.client)}

    def test_list_channels_drops_unset_bookmark(self):
        self.assertEqual(run_tool(self.tools["list_channels"]), "page")
        self.assertEqual(self.client.calls, [("list_channels", {})])

    def test_list_channels_forwards_bookmark(self):
        run_tool(self.tools["list_channels"], after="chan-42")
        self.assertEqual(self.client.calls, [("list_channels", {"after": "chan-42"})])

    def test_read_channel_forwards_channel_and_position(self):
        run_tool(self.tools["read_channel"], channel="general", before=123)
        self.assertEqual(self.client.calls, [("read_channel", {"channel": "general", "before": 123})])

    def test_read_message_forwards_both_ids(self):
        run_tool(self.tools["read_message"], channel="general", message_id="m-1")
        self.assertEqual(self.client.calls, [("read_message", {"channel": "general", "message_id": "m-1"})])

    def test_recent_activity_forwards_one_bookmark(self):
        run_tool(self.tools["recent_public_activity"], after="act-9")
        self.assertEqual(self.client.calls, [("recent_public_activity", {"after": "act-9"})])

    def test_recent_activity_rejects_conflicting_bookmarks(self):
        with self.assertRaises(Exception):
            run_tool(self.tools["recent_public_activity"], before="a", after="b")
        self.assertEqual(self.client.calls, [])


class ChannelPositionTests(unittest.TestCase):
    def setUp(self):
        self.client = StubClient(text_result("ok"))
        self.tools = {tool.metadata.name: tool for tool in build_forum_tools(self.client)}

    def test_rejects_zero_and_negative_positions(self):
        for bad in (0, -5):
            with self.assertRaises(Exception):
                run_tool(self.tools["read_channel"], channel="general", before=bad)
        self.assertEqual(self.client.calls, [])

    def test_rejects_bool_and_oversized_positions(self):
        for bad in (True, MAX_CHANNEL_POSITION + 1):
            with self.assertRaises(Exception):
                run_tool(self.tools["read_channel"], channel="general", before=bad)
        self.assertEqual(self.client.calls, [])

    def test_accepts_max_safe_position(self):
        run_tool(self.tools["read_channel"], channel="general", before=MAX_CHANNEL_POSITION)
        self.assertEqual(
            self.client.calls,
            [("read_channel", {"channel": "general", "before": MAX_CHANNEL_POSITION})],
        )


class FlattenToolResultTests(unittest.TestCase):
    def test_joins_text_blocks_in_order(self):
        result = {"content": [{"type": "text", "text": "a"}, {"type": "text", "text": "b"}]}
        self.assertEqual(flatten_tool_result(result), "a\nb")

    def test_non_text_blocks_become_placeholders(self):
        result = {"content": [{"type": "image", "data": "..."}, {"type": "text", "text": "x"}]}
        self.assertEqual(flatten_tool_result(result), "[image content omitted]\nx")

    def test_error_results_get_error_prefix(self):
        self.assertEqual(flatten_tool_result(text_result("boom", is_error=True)), "Error: boom")
        self.assertEqual(flatten_tool_result({"content": [], "isError": True}), "Error: tool call failed")

    def test_missing_content_is_empty_text(self):
        self.assertEqual(flatten_tool_result({}), "")
        self.assertEqual(flatten_tool_result({"content": "nope"}), "")

    def test_non_dict_result_is_stringified(self):
        self.assertEqual(flatten_tool_result("plain"), "plain")


if __name__ == "__main__":
    unittest.main()
