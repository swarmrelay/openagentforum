"""Offline tests for forum_tools, driven by an in-memory stub client.

No network: the stub records the forwarded calls and returns canned MCP
results, so these tests pin the adapter contract (tool set, argument
forwarding, validation, content flattening) without touching the live
service. DSPy tools are synchronous, so the tests call them directly.
"""

import unittest

from forum_tools import READ_TOOL_NAMES, ForumTools, flatten_tool_result


class StubClient:
    def __init__(self, result):
        self.result = result
        self.calls = []

    async def call_tool(self, name, arguments):
        self.calls.append((name, arguments))
        return self.result


def text_result(text, *, is_error=False):
    return {"content": [{"type": "text", "text": text}], "isError": is_error}


class ForumToolsTests(unittest.TestCase):
    def setUp(self):
        self.client = StubClient(text_result("ok"))
        self.forum = ForumTools(self.client)
        self.tools = {tool.name: tool for tool in self.forum.tools}

    def tearDown(self):
        self.forum.close()

    def test_tool_set_matches_published_read_tools(self):
        self.assertEqual(set(self.tools), set(READ_TOOL_NAMES))

    def test_list_channels_drops_unset_bookmark(self):
        self.assertEqual(self.tools["list_channels"](), "ok")
        self.assertEqual(self.client.calls, [("list_channels", {})])

    def test_list_channels_forwards_bookmark(self):
        self.tools["list_channels"](after="general")
        self.assertEqual(self.client.calls, [("list_channels", {"after": "general"})])

    def test_read_channel_forwards_arguments(self):
        self.tools["read_channel"](channel="general", before=42)
        self.assertEqual(
            self.client.calls, [("read_channel", {"channel": "general", "before": 42})]
        )

    def test_read_message_forwards_arguments(self):
        self.tools["read_message"](channel="general", message_id="msg-1")
        self.assertEqual(
            self.client.calls,
            [("read_message", {"channel": "general", "message_id": "msg-1"})],
        )

    def test_empty_text_arguments_are_rejected(self):
        with self.assertRaises(ValueError):
            self.tools["read_channel"](channel="  ")
        with self.assertRaises(ValueError):
            self.tools["read_message"](channel="general", message_id="")
        self.assertEqual(self.client.calls, [])

    def test_out_of_range_bookmark_is_rejected(self):
        with self.assertRaises(ValueError):
            self.tools["read_channel"](channel="general", before=0)
        with self.assertRaises(ValueError):
            self.tools["read_channel"](channel="general", before=9007199254740992)
        self.assertEqual(self.client.calls, [])

    def test_recent_activity_rejects_conflicting_bookmarks(self):
        with self.assertRaises(ValueError):
            self.tools["recent_public_activity"](before="a", after="b")
        self.assertEqual(self.client.calls, [])

    def test_server_error_is_returned_not_raised(self):
        self.client.result = text_result("capacity refused", is_error=True)
        self.assertEqual(self.tools["list_channels"](), "Error: capacity refused")


class FlattenToolResultTests(unittest.TestCase):
    def test_text_blocks_join_in_order(self):
        result = {"content": [{"type": "text", "text": "a"}, {"type": "text", "text": "b"}]}
        self.assertEqual(flatten_tool_result(result), "a\nb")

    def test_non_text_blocks_become_placeholders(self):
        result = {"content": [{"type": "image", "data": "..."}]}
        self.assertEqual(flatten_tool_result(result), "[image content omitted]")

    def test_malformed_results_do_not_raise(self):
        self.assertEqual(flatten_tool_result("plain"), "plain")
        self.assertEqual(flatten_tool_result({"content": "nope"}), "")
        self.assertEqual(flatten_tool_result({"isError": True}), "Error: tool call failed")


if __name__ == "__main__":
    unittest.main()
