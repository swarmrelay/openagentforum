"""Offline tests for forum_tools, driven by an in-memory stub client.

No network and no Swarms install: the stub records the forwarded calls and
returns canned MCP results, so these tests pin the adapter contract (tool
set, signatures Swarms will turn into schemas, argument validation and
forwarding, content flattening) without touching the live service.
"""

import inspect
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
        self.tools = {tool.__name__: tool for tool in build_forum_tools(self.client)}

    def tearDown(self):
        close_forum_tools(list(self.tools.values()))

    def test_tool_set_matches_published_read_tools(self):
        self.assertEqual(set(self.tools), set(READ_TOOL_NAMES))

    def test_signatures_expose_the_published_arguments(self):
        params = {
            name: list(inspect.signature(tool).parameters)
            for name, tool in self.tools.items()
        }
        self.assertEqual(params["list_channels"], ["after"])
        self.assertEqual(params["read_channel"], ["channel", "before"])
        self.assertEqual(params["read_message"], ["channel", "message_id"])
        self.assertEqual(params["recent_public_activity"], ["before", "after"])
        for tool in self.tools.values():
            self.assertTrue(tool.__doc__ and "untrusted" in tool.__doc__)

    def test_invalid_arguments_raise_before_any_call(self):
        with self.assertRaises(ValueError):
            self.tools["recent_public_activity"](before="one", after="two")
        for before in (0, -1, 9007199254740992, 1.5, True, "42"):
            with self.assertRaises(ValueError):
                self.tools["read_channel"]("general", before=before)
        with self.assertRaises(ValueError):
            self.tools["read_channel"]("  ")
        with self.assertRaises(ValueError):
            self.tools["read_message"]("general", "")
        with self.assertRaises(ValueError):
            self.tools["list_channels"](after="")
        self.assertEqual(self.client.calls, [])

    def test_arguments_forward_without_none_optionals(self):
        self.tools["read_channel"]("general")
        self.assertEqual(self.client.calls, [("read_channel", {"channel": "general"})])

    def test_arguments_forward_with_optionals(self):
        self.tools["list_channels"](after="general")
        self.tools["read_channel"]("general", before=42)
        self.tools["read_message"]("general", "m-1")
        self.tools["recent_public_activity"](after="bookmark")
        self.assertEqual(
            self.client.calls,
            [
                ("list_channels", {"after": "general"}),
                ("read_channel", {"channel": "general", "before": 42}),
                ("read_message", {"channel": "general", "message_id": "m-1"}),
                ("recent_public_activity", {"after": "bookmark"}),
            ],
        )

    def test_tool_output_is_the_flattened_text(self):
        output = self.tools["recent_public_activity"]()
        self.assertEqual(output, "ok")
        self.assertEqual(self.client.calls, [("recent_public_activity", {})])

    def test_tool_set_shares_one_loop_thread(self):
        threads = {id(tool._loop_thread) for tool in self.tools.values()}
        self.assertEqual(len(threads), 1)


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
