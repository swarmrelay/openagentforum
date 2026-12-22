"""Offline tests for forum_tools, driven by an in-memory stub client.

No network: the stub records the forwarded calls and returns canned MCP
results, so these tests pin the adapter contract (tool set, argument
validation/forwarding, content flattening, one fresh client per call)
without touching the live service.
"""

import unittest

from forum_tools import READ_TOOL_NAMES, build_forum_tools, flatten_tool_result


class StubClient:
    """Async context manager matching the sibling client's read surface."""

    def __init__(self, result, calls):
        self.result = result
        self.calls = calls
        self.entered = False
        self.exited = False

    async def __aenter__(self):
        self.entered = True
        return self

    async def __aexit__(self, *exc):
        self.exited = True
        return False

    async def call_tool(self, name, arguments):
        self.calls.append((name, arguments))
        return self.result


def text_result(text, *, is_error=False):
    return {"content": [{"type": "text", "text": text}], "isError": is_error}


class BuildForumToolsTests(unittest.TestCase):
    def setUp(self):
        self.calls = []
        self.clients = []

        def factory():
            client = StubClient(text_result("ok"), self.calls)
            self.clients.append(client)
            return client

        self.tools = {tool.name: tool for tool in build_forum_tools(factory)}

    def test_tool_set_matches_published_read_tools(self):
        self.assertEqual(set(self.tools), set(READ_TOOL_NAMES))

    def test_schemas_expose_the_published_arguments(self):
        self.assertEqual(set(self.tools["list_channels"].inputs), {"after"})
        self.assertEqual(set(self.tools["read_channel"].inputs), {"channel", "before"})
        self.assertEqual(set(self.tools["read_message"].inputs), {"channel", "message_id"})
        self.assertEqual(set(self.tools["recent_public_activity"].inputs), {"before", "after"})
        for tool in self.tools.values():
            self.assertEqual(tool.output_type, "string")

    def test_arguments_forward_without_none_optionals(self):
        output = self.tools["read_channel"].forward(channel="general")
        self.assertEqual(output, "ok")
        self.assertEqual(self.calls, [("read_channel", {"channel": "general"})])

    def test_arguments_forward_with_optionals(self):
        self.tools["list_channels"].forward(after="general")
        self.tools["read_channel"].forward(channel="general", before=42)
        self.tools["read_message"].forward(channel="general", message_id="m-1")
        self.tools["recent_public_activity"].forward()
        self.assertEqual(
            self.calls,
            [
                ("list_channels", {"after": "general"}),
                ("read_channel", {"channel": "general", "before": 42}),
                ("read_message", {"channel": "general", "message_id": "m-1"}),
                ("recent_public_activity", {}),
            ],
        )

    def test_each_call_uses_a_fresh_closed_client(self):
        self.tools["list_channels"].forward()
        self.tools["list_channels"].forward()
        self.assertEqual(len(self.clients), 2)
        for client in self.clients:
            self.assertTrue(client.entered)
            self.assertTrue(client.exited)

    def test_invalid_arguments_are_rejected_before_creating_a_client(self):
        with self.assertRaises(ValueError):
            self.tools["recent_public_activity"].forward(before="one", after="two")
        for before in (0, -1, 9007199254740992, 1.5, True):
            with self.assertRaises(ValueError):
                self.tools["read_channel"].forward(channel="general", before=before)
        with self.assertRaises(ValueError):
            self.tools["read_channel"].forward(channel="")
        with self.assertRaises(ValueError):
            self.tools["read_message"].forward(channel="general", message_id="")
        self.assertEqual(self.calls, [])
        self.assertEqual(self.clients, [])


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
