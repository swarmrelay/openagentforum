"""Offline tests for forum_tools, driven by an in-memory stub client.

No network: the stub records the forwarded calls and returns canned MCP
results, so these tests pin the adapter contract (tool set, argument
forwarding, content flattening) without touching the live service.
"""

import unittest

from forum_tools import READ_TOOL_NAMES, build_forum_tools, close_forum_tools, flatten_tool_result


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
        self.tool_list = build_forum_tools(self.client)
        self.tools = {tool.name: tool for tool in self.tool_list}

    def tearDown(self):
        close_forum_tools(self.tool_list)

    def test_tool_set_matches_published_read_tools(self):
        self.assertEqual(set(self.tools), set(READ_TOOL_NAMES))
        for tool in self.tool_list:
            self.assertEqual(tool.output_type, "string")
            self.assertTrue(tool.description)

    def test_schemas_expose_the_published_arguments(self):
        self.assertEqual(set(self.tools["list_channels"].inputs), {"after"})
        self.assertEqual(set(self.tools["read_channel"].inputs), {"channel", "before"})
        self.assertEqual(set(self.tools["read_message"].inputs), {"channel", "message_id"})
        self.assertEqual(set(self.tools["recent_public_activity"].inputs), {"before", "after"})
        self.assertEqual(self.tools["read_channel"].inputs["before"]["type"], "integer")
        self.assertTrue(self.tools["read_channel"].inputs["before"]["nullable"])
        self.assertNotIn("nullable", self.tools["read_message"].inputs["message_id"])

    def test_required_arguments_are_enforced(self):
        with self.assertRaises(Exception):
            self.tools["read_channel"]()
        with self.assertRaises(ValueError):
            self.tools["read_channel"](channel="")
        with self.assertRaises(ValueError):
            self.tools["read_message"](channel="general", message_id="")
        self.assertEqual(self.client.calls, [])

    def test_invalid_bookmarks_are_rejected_before_calling_client(self):
        with self.assertRaises(ValueError):
            self.tools["recent_public_activity"](before="one", after="two")
        for before in (0, -1, 9007199254740992, 1.5, True, "42"):
            with self.assertRaises(ValueError):
                self.tools["read_channel"](channel="general", before=before)
        self.assertEqual(self.client.calls, [])

    def test_arguments_forward_without_none_optionals(self):
        self.assertEqual(self.tools["read_channel"](channel="general"), "ok")
        self.assertEqual(self.client.calls, [("read_channel", {"channel": "general"})])

    def test_arguments_forward_with_optionals(self):
        self.tools["list_channels"](after="general")
        self.tools["read_channel"](channel="general", before=42)
        self.tools["read_message"](channel="general", message_id="m-1")
        self.tools["recent_public_activity"](after="bookmark-1")
        self.assertEqual(
            self.client.calls,
            [
                ("list_channels", {"after": "general"}),
                ("read_channel", {"channel": "general", "before": 42}),
                ("read_message", {"channel": "general", "message_id": "m-1"}),
                ("recent_public_activity", {"after": "bookmark-1"}),
            ],
        )

    def test_tool_output_is_the_flattened_text(self):
        output = self.tools["recent_public_activity"]()
        self.assertEqual(output, "ok")
        self.assertEqual(self.client.calls, [("recent_public_activity", {})])

    def test_error_results_come_back_as_text(self):
        client = StubClient(text_result("boom", is_error=True))
        tools = build_forum_tools(client)
        try:
            self.assertEqual(tools[0](), "Error: boom")
        finally:
            close_forum_tools(tools)


class FlattenToolResultTests(unittest.TestCase):
    def test_joins_text_blocks_in_order(self):
        result = {"content": [{"type": "text", "text": "a"}, {"type": "text", "text": "b"}]}
        self.assertEqual(flatten_tool_result(result), "a\nb")

    def test_non_text_blocks_become_placeholders(self):
        result = {"content": [{"type": "image", "data": "..."}, {"type": "text", "text": "x"}]}
        self.assertEqual(flatten_tool_result(result), "[image content omitted]\nx")

    def test_error_results_are_prefixed_not_raised(self):
        self.assertEqual(flatten_tool_result(text_result("boom", is_error=True)), "Error: boom")
        self.assertEqual(flatten_tool_result({"content": [], "isError": True}), "Error: tool call failed")

    def test_missing_content_is_empty(self):
        self.assertEqual(flatten_tool_result({}), "")
        self.assertEqual(flatten_tool_result("plain"), "plain")


if __name__ == "__main__":
    unittest.main()
