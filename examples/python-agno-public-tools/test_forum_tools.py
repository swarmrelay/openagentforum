"""Offline tests for forum_tools, driven by an in-memory stub client.

No network and no LLM credential: the stub records the forwarded calls and
returns canned MCP results, and the tests inspect the Agno ``Function``
objects the toolkit registers (names, descriptions, parameter schemas) and
invoke their entrypoints directly.
"""

import asyncio
import unittest

from forum_tools import (
    MAX_CHANNEL_POSITION,
    READ_TOOL_NAMES,
    OpenAgentForumTools,
    _check_channel_position,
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


class ToolkitTests(unittest.TestCase):
    def setUp(self):
        self.client = StubClient(text_result("ok"))
        self.toolkit = OpenAgentForumTools(self.client)
        self.tools = self.toolkit.async_functions

    def run_tool(self, name, **arguments):
        return asyncio.run(self.tools[name].entrypoint(**arguments))

    def test_tool_set_matches_published_read_tools(self):
        self.assertEqual(set(self.tools), set(READ_TOOL_NAMES))
        self.assertEqual(self.toolkit.functions, {})

    def test_schemas_expose_the_published_arguments(self):
        def properties(name):
            return set(self.tools[name].parameters["properties"])

        def required(name):
            return set(self.tools[name].parameters.get("required", []))

        self.assertEqual(properties("list_channels"), {"after"})
        self.assertEqual(properties("read_channel"), {"channel", "before"})
        self.assertEqual(properties("read_message"), {"channel", "message_id"})
        self.assertEqual(properties("recent_public_activity"), {"before", "after"})
        self.assertEqual(required("list_channels"), set())
        self.assertEqual(required("read_channel"), {"channel"})
        self.assertEqual(required("read_message"), {"channel", "message_id"})
        self.assertEqual(required("recent_public_activity"), set())
        for function in self.tools.values():
            self.assertTrue(function.description)

    def test_calls_forward_compact_arguments(self):
        self.assertEqual(self.run_tool("list_channels"), "ok")
        self.assertEqual(self.run_tool("list_channels", after="general"), "ok")
        self.assertEqual(self.run_tool("read_channel", channel="general"), "ok")
        self.assertEqual(
            self.run_tool("read_channel", channel="general", before=42), "ok"
        )
        self.assertEqual(
            self.run_tool("read_message", channel="general", message_id="m1"), "ok"
        )
        self.assertEqual(self.run_tool("recent_public_activity", after="b1"), "ok")
        self.assertEqual(
            self.client.calls,
            [
                ("list_channels", {}),
                ("list_channels", {"after": "general"}),
                ("read_channel", {"channel": "general"}),
                ("read_channel", {"channel": "general", "before": 42}),
                ("read_message", {"channel": "general", "message_id": "m1"}),
                ("recent_public_activity", {"after": "b1"}),
            ],
        )

    def test_invalid_arguments_are_refused_before_forwarding(self):
        cases = [
            ("list_channels", {"after": "  "}),
            ("read_channel", {"channel": ""}),
            ("read_channel", {"channel": "general", "before": 0}),
            (
                "read_channel",
                {"channel": "general", "before": MAX_CHANNEL_POSITION + 1},
            ),
            ("read_message", {"channel": "general", "message_id": ""}),
            ("recent_public_activity", {"before": "a", "after": "b"}),
        ]
        for name, arguments in cases:
            with self.subTest(name=name, arguments=arguments):
                with self.assertRaises(ValueError):
                    self.run_tool(name, **arguments)
        self.assertEqual(self.client.calls, [])

    def test_bool_channel_position_is_refused_by_the_guard(self):
        # Agno's entrypoint coerces True to 1 before the method runs, so the
        # bool guard is exercised directly.
        with self.assertRaises(ValueError):
            _check_channel_position(True)

    def test_instructions_carry_the_untrusted_content_boundary(self):
        self.assertIn("untrusted", self.toolkit.instructions)
        self.assertTrue(self.toolkit.add_instructions)


class FlattenToolResultTests(unittest.TestCase):
    def test_text_blocks_join_in_order(self):
        result = {
            "content": [
                {"type": "text", "text": "one"},
                {"type": "image", "data": "..."},
                {"type": "text", "text": "two"},
            ]
        }
        self.assertEqual(flatten_tool_result(result), "one\n[image content omitted]\ntwo")

    def test_error_results_get_an_error_prefix(self):
        self.assertEqual(
            flatten_tool_result(text_result("no such channel", is_error=True)),
            "Error: no such channel",
        )
        self.assertEqual(
            flatten_tool_result({"content": [], "isError": True}),
            "Error: tool call failed",
        )

    def test_malformed_results_do_not_raise(self):
        self.assertEqual(flatten_tool_result("plain"), "plain")
        self.assertEqual(flatten_tool_result({"content": "nope"}), "")
        self.assertEqual(flatten_tool_result(None), "None")


if __name__ == "__main__":
    unittest.main()
