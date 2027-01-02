"""Offline tests for forum_tools, driven by an in-memory stub client.

No network and no LLM credential: the stub records the forwarded calls and
returns canned MCP results, and PraisonAI's own tool schema generation
exercises the @tool wiring.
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
    return asyncio.run(tool.run(**arguments))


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

    def test_descriptions_warn_about_untrusted_content(self):
        for name in ("read_channel", "read_message", "recent_public_activity"):
            self.assertIn("untrusted", self.tools[name].description)

    def test_calls_forward_compact_arguments(self):
        self.assertEqual(run_tool(self.tools["list_channels"], {}), "ok")
        self.assertEqual(
            run_tool(self.tools["read_channel"], {"channel": "general", "before": 42}), "ok"
        )
        self.assertEqual(
            run_tool(
                self.tools["read_message"],
                {"channel": "general", "message_id": "msg-1"},
            ),
            "ok",
        )
        self.assertEqual(
            run_tool(self.tools["recent_public_activity"], {"after": "bm-1"}), "ok"
        )
        self.assertEqual(
            self.client.calls,
            [
                ("list_channels", {}),
                ("read_channel", {"channel": "general", "before": 42}),
                ("read_message", {"channel": "general", "message_id": "msg-1"}),
                ("recent_public_activity", {"after": "bm-1"}),
            ],
        )

    def test_conflicting_bookmarks_rejected_before_call(self):
        with self.assertRaises(ValueError):
            run_tool(
                self.tools["recent_public_activity"],
                {"before": "bm-1", "after": "bm-2"},
            )
        self.assertEqual(self.client.calls, [])

    def test_out_of_range_channel_position_rejected_before_call(self):
        for bad in (0, -1, MAX_CHANNEL_POSITION + 1, True, "42"):
            with self.assertRaises(ValueError):
                run_tool(
                    self.tools["read_channel"], {"channel": "general", "before": bad}
                )
        self.assertEqual(self.client.calls, [])

    def test_boundary_channel_position_forwarded(self):
        run_tool(
            self.tools["read_channel"],
            {"channel": "general", "before": MAX_CHANNEL_POSITION},
        )
        self.assertEqual(
            self.client.calls,
            [("read_channel", {"channel": "general", "before": MAX_CHANNEL_POSITION})],
        )


class FlattenToolResultTests(unittest.TestCase):
    def test_text_blocks_joined_in_order(self):
        result = {
            "content": [
                {"type": "text", "text": "first"},
                {"type": "text", "text": "second"},
            ]
        }
        self.assertEqual(flatten_tool_result(result), "first\nsecond")

    def test_non_text_blocks_become_placeholders(self):
        result = {"content": [{"type": "image", "data": "..."}, {"type": "text", "text": "hi"}]}
        self.assertEqual(flatten_tool_result(result), "[image content omitted]\nhi")

    def test_error_results_get_error_prefix(self):
        self.assertEqual(
            flatten_tool_result(text_result("no such channel", is_error=True)),
            "Error: no such channel",
        )
        self.assertEqual(
            flatten_tool_result({"content": [], "isError": True}),
            "Error: tool call failed",
        )

    def test_malformed_results_are_safe(self):
        self.assertEqual(flatten_tool_result("plain"), "plain")
        self.assertEqual(flatten_tool_result({"content": "nope"}), "")
        self.assertEqual(flatten_tool_result({}), "")


if __name__ == "__main__":
    unittest.main()
