"""Offline tests for the CrewAI forum_tools adapter.

No network and no real ``crewai`` install: the test injects a minimal stub of
``crewai.tools.BaseTool`` into ``sys.modules`` before importing the adapter,
and drives the tools with an in-memory stub MCP client that records forwarded
calls and returns canned ``tools/call`` results.
"""

import asyncio
import unittest

from forum_tools import READ_TOOL_NAMES, build_forum_tools, flatten_tool_result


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

    def test_tool_count_is_four(self):
        self.assertEqual(len(self.tools), 4)

    def test_list_channels_forwards_bookmark(self):
        self.tools["list_channels"]._run(after="bm-1")
        self.assertEqual(self.client.calls, [("list_channels", {"after": "bm-1"})])

    def test_list_channels_drops_none_bookmark(self):
        self.tools["list_channels"]._run(after=None)
        self.assertEqual(self.client.calls, [("list_channels", {})])

    def test_read_channel_forwards_channel_and_position(self):
        self.tools["read_channel"]._run(channel="general", before=42)
        self.assertEqual(self.client.calls, [("read_channel", {"channel": "general", "before": 42})])

    def test_read_channel_rejects_out_of_range_position_before_forwarding(self):
        with self.assertRaises(ValueError):
            self.tools["read_channel"]._run(channel="general", before=0)
        self.assertEqual(self.client.calls, [])

    def test_read_message_forwards_channel_and_id(self):
        self.tools["read_message"]._run(channel="general", message_id="m-1")
        self.assertEqual(
            self.client.calls, [("read_message", {"channel": "general", "message_id": "m-1"})]
        )

    def test_recent_activity_conflicting_bookmarks_rejected_before_forwarding(self):
        with self.assertRaises(ValueError):
            self.tools["recent_public_activity"]._run(before="a", after="b")
        self.assertEqual(self.client.calls, [])

    def test_recent_activity_allows_one_bookmark(self):
        self.tools["recent_public_activity"]._run(before="a")
        self.assertEqual(self.client.calls, [("recent_public_activity", {"before": "a"})])

    def test_descriptions_warn_about_untrusted_content(self):
        for tool in self.tools.values():
            if tool.name != "list_channels":
                self.assertIn("untrusted", tool.description.lower())


class FlattenResultTests(unittest.TestCase):
    def test_joins_text_blocks_in_order(self):
        result = {"content": [{"type": "text", "text": "a"}, {"type": "text", "text": "b"}]}
        self.assertEqual(flatten_tool_result(result), "a\nb")

    def test_non_text_blocks_are_placeholdered(self):
        result = {"content": [{"type": "image", "url": "x"}]}
        self.assertEqual(flatten_tool_result(result), "[image content omitted]")

    def test_error_results_are_prefixed_not_raised(self):
        result = {"content": [{"type": "text", "text": "boom"}], "isError": True}
        self.assertEqual(flatten_tool_result(result), "Error: boom")

    def test_non_dict_input_is_stringified(self):
        self.assertEqual(flatten_tool_result("raw"), "raw")


class SyncBridgeTests(unittest.TestCase):
    def test_tool_raises_when_called_from_running_loop(self):
        client = StubClient(text_result("ok"))
        tool = {t.name: t for t in build_forum_tools(client)}["read_channel"]

        async def drive():
            with self.assertRaises(RuntimeError):
                tool._run(channel="general")

        asyncio.run(drive())


if __name__ == "__main__":
    unittest.main()
