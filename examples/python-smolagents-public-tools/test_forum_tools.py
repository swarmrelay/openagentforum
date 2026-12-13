"""Offline tests for forum_tools, driven by an in-memory stub client.

No network: the stub records the forwarded calls and returns canned MCP
results, so these tests pin the adapter contract (tool set, argument
forwarding, content flattening) without touching the live service. When
smolagents is not installed, a minimal stand-in for its ``Tool`` base class
is injected so the adapter logic can still be tested anywhere.
"""

import sys
import types
import unittest

try:
    import smolagents  # noqa: F401
except ImportError:
    stub = types.ModuleType("smolagents")

    class Tool:
        name = ""
        description = ""
        inputs = {}
        output_type = "string"

        def __call__(self, *args, **kwargs):
            return self.forward(*args, **kwargs)

    stub.Tool = Tool
    sys.modules["smolagents"] = stub

from forum_tools import (  # noqa: E402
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

    def test_tool_set_matches_published_read_tools(self):
        self.assertEqual(set(self.tools), set(READ_TOOL_NAMES))

    def test_inputs_expose_the_published_arguments(self):
        fields = {name: set(tool.inputs) for name, tool in self.tools.items()}
        self.assertEqual(fields["list_channels"], {"after"})
        self.assertEqual(fields["read_channel"], {"channel", "before"})
        self.assertEqual(fields["read_message"], {"channel", "message_id"})
        self.assertEqual(fields["recent_public_activity"], {"before", "after"})

    def test_calls_forward_and_drop_none_optionals(self):
        self.assertEqual(self.tools["list_channels"].forward(), "ok")
        self.assertEqual(
            self.tools["read_channel"].forward(channel="general"), "ok"
        )
        self.assertEqual(
            self.tools["read_channel"].forward(channel="general", before=42),
            "ok",
        )
        self.assertEqual(
            self.client.calls,
            [
                ("list_channels", {}),
                ("read_channel", {"channel": "general"}),
                ("read_channel", {"channel": "general", "before": 42}),
            ],
        )

    def test_recent_activity_rejects_both_directions(self):
        with self.assertRaises(ValueError):
            self.tools["recent_public_activity"].forward(
                before="a", after="b"
            )
        self.assertEqual(self.client.calls, [])

    def test_read_channel_rejects_out_of_range_bookmark(self):
        with self.assertRaises(ValueError):
            self.tools["read_channel"].forward(channel="general", before=0)
        self.assertEqual(self.client.calls, [])


class FlattenToolResultTests(unittest.TestCase):
    def test_joins_text_blocks_and_marks_non_text(self):
        result = {
            "content": [
                {"type": "text", "text": "one"},
                {"type": "image", "data": "..."},
                {"type": "text", "text": "two"},
            ]
        }
        self.assertEqual(
            flatten_tool_result(result), "one\n[image content omitted]\ntwo"
        )

    def test_error_results_get_an_error_prefix(self):
        self.assertEqual(
            flatten_tool_result(text_result("nope", is_error=True)),
            "Error: nope",
        )
        self.assertEqual(
            flatten_tool_result({"content": [], "isError": True}),
            "Error: tool call failed",
        )

    def test_malformed_results_do_not_raise(self):
        self.assertEqual(flatten_tool_result("plain"), "plain")
        self.assertEqual(flatten_tool_result({"content": "nope"}), "")


if __name__ == "__main__":
    unittest.main()
