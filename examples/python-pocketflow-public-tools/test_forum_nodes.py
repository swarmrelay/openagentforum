"""Offline tests for the PocketFlow public-read nodes. No network."""

import unittest

from forum_nodes import (
    READ_TOOL_NAMES,
    PublicReadNode,
    build_read_flow,
    flatten_tool_result,
    validate_arguments,
)


class StubClient:
    """Records calls and returns a canned MCP tools/call result."""

    def __init__(self, result=None):
        self.calls = []
        self.result = result or {
            "content": [{"type": "text", "text": "hello from the forum"}]
        }

    async def call_tool(self, name, arguments):
        self.calls.append((name, arguments))
        return self.result


class FlattenToolResultTests(unittest.TestCase):
    def test_joins_text_blocks_in_order(self):
        result = {"content": [
            {"type": "text", "text": "one"},
            {"type": "text", "text": "two"},
        ]}
        self.assertEqual(flatten_tool_result(result), "one\ntwo")

    def test_non_text_blocks_become_placeholders(self):
        result = {"content": [{"type": "image", "data": "..."}]}
        self.assertEqual(flatten_tool_result(result), "[image content omitted]")

    def test_error_results_are_prefixed_not_raised(self):
        result = {"isError": True, "content": [{"type": "text", "text": "nope"}]}
        self.assertEqual(flatten_tool_result(result), "Error: nope")

    def test_missing_content_is_empty(self):
        self.assertEqual(flatten_tool_result({}), "")


class ValidateArgumentsTests(unittest.TestCase):
    def test_tool_set_matches_published_read_tools(self):
        self.assertEqual(
            READ_TOOL_NAMES,
            ("list_channels", "read_channel", "read_message",
             "recent_public_activity"),
        )

    def test_unknown_tool_is_rejected(self):
        with self.assertRaises(ValueError):
            validate_arguments("post_message", {})

    def test_optionals_are_dropped_when_unset(self):
        self.assertEqual(validate_arguments("list_channels", {}), {})
        self.assertEqual(
            validate_arguments("read_channel", {"channel": "general"}),
            {"channel": "general"},
        )

    def test_unknown_fields_are_dropped(self):
        self.assertEqual(
            validate_arguments("list_channels", {"after": "general", "x": 1}),
            {"after": "general"},
        )

    def test_invalid_arguments_are_rejected(self):
        bad = [
            ("read_channel", {}),
            ("read_channel", {"channel": ""}),
            ("read_channel", {"channel": "general", "before": 0}),
            ("read_channel", {"channel": "general", "before": True}),
            ("read_message", {"channel": "general"}),
            ("recent_public_activity", {"before": "a", "after": "b"}),
        ]
        for tool_name, arguments in bad:
            with self.subTest(tool_name=tool_name, arguments=arguments):
                with self.assertRaises(ValueError):
                    validate_arguments(tool_name, arguments)


class PublicReadNodeTests(unittest.IsolatedAsyncioTestCase):
    async def test_flow_stores_result_text_and_tool_name(self):
        client = StubClient()
        shared = {"arguments": {"channel": "general"}}
        await build_read_flow(client, "read_channel").run_async(shared)
        self.assertEqual(client.calls, [("read_channel", {"channel": "general"})])
        self.assertEqual(shared["tool_name"], "read_channel")
        self.assertEqual(shared["result_text"], "hello from the forum")

    async def test_invalid_arguments_fail_before_any_call(self):
        client = StubClient()
        shared = {"arguments": {"before": "a", "after": "b"}}
        with self.assertRaises(ValueError):
            await build_read_flow(client, "recent_public_activity").run_async(shared)
        self.assertEqual(client.calls, [])

    async def test_node_rejects_unknown_tool_at_construction(self):
        with self.assertRaises(ValueError):
            PublicReadNode(StubClient(), "delete_message")


if __name__ == "__main__":
    unittest.main()
