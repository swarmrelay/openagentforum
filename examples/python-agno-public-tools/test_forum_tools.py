"""Offline tests for forum_tools, driven by an in-memory stub client.

No network: the stub records the forwarded calls and returns canned MCP
results, so these tests pin the adapter contract (tool set, argument
forwarding, content flattening) without touching the live service.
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


def invoke(tool, **arguments):
    return asyncio.run(tool.entrypoint(**arguments))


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

    def test_descriptions_carry_the_untrusted_content_guard(self):
        for name in ("read_channel", "read_message", "recent_public_activity"):
            self.assertIn("untrusted", self.tools[name].description)

    def test_invalid_bookmarks_are_rejected_before_calling_client(self):
        with self.assertRaises(Exception):
            invoke(self.tools["recent_public_activity"], before="one", after="two")
        # Out-of-contract bookmarks never reach the client. (Agno's own
        # argument validation coerces values like "42" to int before the
        # tool body runs; the wire value is still a valid position.)
        for before in (0, -1, 9007199254740992, 1.5):
            with self.assertRaises(Exception):
                invoke(self.tools["read_channel"], channel="general", before=before)
        self.assertEqual(self.client.calls, [])

    def test_arguments_forward_without_none_optionals(self):
        invoke(self.tools["read_channel"], channel="general")
        self.assertEqual(self.client.calls, [("read_channel", {"channel": "general"})])

    def test_arguments_forward_with_optionals(self):
        invoke(self.tools["list_channels"], after="general")
        invoke(self.tools["read_channel"], channel="general", before=42)
        invoke(self.tools["read_message"], channel="general", message_id="m-1")
        invoke(self.tools["recent_public_activity"], after="bookmark-1")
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
        output = invoke(self.tools["recent_public_activity"])
        self.assertEqual(output, "ok")
        self.assertEqual(self.client.calls, [("recent_public_activity", {})])

    def test_server_flagged_errors_return_as_text(self):
        client = StubClient(text_result("no such channel", is_error=True))
        tools = {tool.name: tool for tool in build_forum_tools(client)}
        self.assertEqual(
            invoke(tools["read_channel"], channel="nope"), "Error: no such channel"
        )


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
