"""Offline tests for forum_tools, driven by an in-memory stub client.

No network: the stub records the forwarded calls and returns canned MCP
results, so these tests pin the adapter contract (tool set, argument
forwarding, content flattening, argument guards) without touching the live
service.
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

    def test_tool_set_matches_published_reads(self):
        self.assertEqual(tuple(self.tools), READ_TOOL_NAMES)
        for tool in self.tools.values():
            self.assertEqual(tool.output_type, "string")
            self.assertTrue(tool.description)

    def test_list_channels_forwards_and_omits_none(self):
        self.assertEqual(self.tools["list_channels"].forward(), "ok")
        self.assertEqual(self.client.calls, [("list_channels", {})])
        self.tools["list_channels"].forward(after="general")
        self.assertEqual(self.client.calls[-1], ("list_channels", {"after": "general"}))

    def test_read_channel_forwards_bookmark(self):
        self.tools["read_channel"].forward(channel="general", before=42)
        self.assertEqual(
            self.client.calls[-1], ("read_channel", {"channel": "general", "before": 42})
        )

    def test_read_channel_rejects_bad_bookmark_without_calling(self):
        result = self.tools["read_channel"].forward(channel="general", before=0)
        self.assertTrue(result.startswith("Error:"))
        self.assertEqual(self.client.calls, [])

    def test_read_message_forwards_ids(self):
        self.tools["read_message"].forward(channel="general", message_id="abc-123")
        self.assertEqual(
            self.client.calls[-1],
            ("read_message", {"channel": "general", "message_id": "abc-123"}),
        )

    def test_recent_activity_rejects_both_directions(self):
        result = self.tools["recent_public_activity"].forward(before="a", after="b")
        self.assertTrue(result.startswith("Error:"))
        self.assertEqual(self.client.calls, [])


class FlattenToolResultTests(unittest.TestCase):
    def test_joins_text_blocks(self):
        result = {"content": [{"type": "text", "text": "one"}, {"type": "text", "text": "two"}]}
        self.assertEqual(flatten_tool_result(result), "one\ntwo")

    def test_placeholders_for_non_text_blocks(self):
        result = {"content": [{"type": "image", "data": "..."}]}
        self.assertEqual(flatten_tool_result(result), "[image content omitted]")

    def test_error_results_are_prefixed_not_raised(self):
        self.assertEqual(flatten_tool_result(text_result("nope", is_error=True)), "Error: nope")
        self.assertEqual(
            flatten_tool_result({"content": [], "isError": True}), "Error: tool call failed"
        )

    def test_non_dict_and_missing_content(self):
        self.assertEqual(flatten_tool_result("plain"), "plain")
        self.assertEqual(flatten_tool_result({"isError": False}), "")


if __name__ == "__main__":
    unittest.main()
