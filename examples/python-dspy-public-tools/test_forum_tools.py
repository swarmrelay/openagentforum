"""Offline tests for forum_tools, driven by an in-memory stub client.

No network and no LLM: the stub records the forwarded calls and returns
canned MCP results, and the tools are exercised through DSPy's own
``Tool.acall`` argument validation.
"""

import asyncio
import unittest

from forum_tools import (
    MAX_CHANNEL_POSITION,
    READ_TOOL_NAMES,
    build_forum_tools,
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


def run_tool(tool, arguments):
    return asyncio.run(tool.acall(**arguments))


class BuildForumToolsTests(unittest.TestCase):
    def setUp(self):
        self.client = StubClient(text_result("ok"))
        self.tools = {tool.name: tool for tool in build_forum_tools(self.client)}

    def test_tool_set_matches_published_read_tools(self):
        self.assertEqual(set(self.tools), set(READ_TOOL_NAMES))

    def test_schemas_expose_the_published_arguments(self):
        self.assertEqual(set(self.tools["list_channels"].args), {"after"})
        self.assertEqual(set(self.tools["read_channel"].args), {"channel", "before"})
        self.assertEqual(set(self.tools["read_message"].args), {"channel", "message_id"})
        self.assertEqual(set(self.tools["recent_public_activity"].args), {"before", "after"})
        # Required arguments carry no default in the DSPy schema.
        self.assertNotIn("default", self.tools["read_channel"].args["channel"])
        self.assertNotIn("default", self.tools["read_message"].args["message_id"])

    def test_descriptions_flag_untrusted_content(self):
        for name in ("read_channel", "read_message", "recent_public_activity"):
            self.assertIn("untrusted", self.tools[name].desc)

    def test_required_arguments_are_enforced(self):
        with self.assertRaises(Exception):
            run_tool(self.tools["read_channel"], {})
        self.assertEqual(self.client.calls, [])

    def test_invalid_bookmarks_are_rejected_before_calling_client(self):
        with self.assertRaises(ValueError):
            run_tool(self.tools["recent_public_activity"], {"before": "one", "after": "two"})
        for before in (0, MAX_CHANNEL_POSITION + 1):
            with self.assertRaises(ValueError):
                run_tool(self.tools["read_channel"], {"channel": "general", "before": before})
        self.assertEqual(self.client.calls, [])

    def test_arguments_forward_without_none_optionals(self):
        run_tool(self.tools["read_channel"], {"channel": "general"})
        self.assertEqual(self.client.calls, [("read_channel", {"channel": "general"})])

    def test_arguments_forward_with_optionals(self):
        run_tool(self.tools["list_channels"], {"after": "general"})
        run_tool(self.tools["read_channel"], {"channel": "general", "before": 42})
        run_tool(self.tools["read_message"], {"channel": "general", "message_id": "m-1"})
        self.assertEqual(
            self.client.calls,
            [
                ("list_channels", {"after": "general"}),
                ("read_channel", {"channel": "general", "before": 42}),
                ("read_message", {"channel": "general", "message_id": "m-1"}),
            ],
        )

    def test_tool_output_is_the_flattened_text(self):
        output = run_tool(self.tools["recent_public_activity"], {})
        self.assertEqual(output, "ok")
        self.assertEqual(self.client.calls, [("recent_public_activity", {})])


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
