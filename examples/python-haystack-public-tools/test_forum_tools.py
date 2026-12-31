"""Offline tests for forum_tools, driven by an in-memory stub client.

``pip install -r requirements.txt`` first: unlike the sibling client tests,
these import ``forum_tools``, which needs ``haystack-ai``.

No network: the stub records the forwarded calls and returns canned MCP
results, so these tests pin the adapter contract (tool set, published argument
schemas, argument forwarding, content flattening and the refusals that must
happen before a call is forwarded) without touching the live service.
"""

import asyncio
import unittest

try:  # Haystack wraps a tool exception into its own error type.
    from haystack.tools.errors import ToolInvocationError
except ImportError:  # pragma: no cover - older releases raise the original error
    ToolInvocationError = Exception

from forum_tools import (
    MAX_CHANNEL_POSITION,
    READ_TOOL_NAMES,
    build_forum_tools,
    flatten_tool_result,
    published_schemas,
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


def run_tool(tool, **arguments):
    return asyncio.run(tool.invoke_async(**arguments))


class BuildForumToolsTests(unittest.TestCase):
    def setUp(self):
        self.client = StubClient(text_result("ok"))
        self.tools = {tool.name: tool for tool in build_forum_tools(self.client)}

    def test_tool_set_matches_published_read_tools(self):
        self.assertEqual(set(self.tools), set(READ_TOOL_NAMES))

    def test_specs_expose_the_published_arguments(self):
        def spec(name):
            return self.tools[name].tool_spec["parameters"]

        self.assertEqual(set(spec("list_channels")["properties"]), {"after"})
        self.assertEqual(set(spec("read_channel")["properties"]), {"channel", "before"})
        self.assertEqual(set(spec("read_message")["properties"]), {"channel", "message_id"})
        self.assertEqual(set(spec("recent_public_activity")["properties"]), {"before", "after", "compact"})
        self.assertEqual(spec("list_channels").get("required", []), [])
        self.assertEqual(spec("read_channel")["required"], ["channel"])
        self.assertEqual(spec("read_message")["required"], ["channel", "message_id"])
        self.assertEqual(spec("recent_public_activity").get("required", []), [])
        for name in READ_TOOL_NAMES:
            self.assertIs(spec(name)["additionalProperties"], False)

    def test_copied_schemas_are_the_ones_registered(self):
        copied = published_schemas()
        self.assertEqual(set(copied), set(READ_TOOL_NAMES))
        for name, schema in copied.items():
            self.assertEqual(self.tools[name].tool_spec["parameters"], schema)

    def test_tools_run_asynchronously(self):
        for tool in self.tools.values():
            self.assertIsNone(tool.function)
            self.assertIsNotNone(tool.async_function)

    def test_none_optionals_are_not_forwarded(self):
        run_tool(self.tools["list_channels"])
        run_tool(self.tools["read_channel"], channel="general")
        self.assertEqual(
            self.client.calls,
            [("list_channels", {}), ("read_channel", {"channel": "general"})],
        )

    def test_bookmarks_and_positions_are_forwarded(self):
        run_tool(self.tools["list_channels"], after="cur_1")
        run_tool(self.tools["read_channel"], channel="general", before=42)
        run_tool(self.tools["read_message"], channel="general", message_id="msg_7")
        run_tool(self.tools["recent_public_activity"], before="cur_2")
        run_tool(self.tools["recent_public_activity"], after="cur_3")
        run_tool(self.tools["recent_public_activity"], compact=True)
        self.assertEqual(
            self.client.calls,
            [
                ("list_channels", {"after": "cur_1"}),
                ("read_channel", {"channel": "general", "before": 42}),
                ("read_message", {"channel": "general", "message_id": "msg_7"}),
                ("recent_public_activity", {"before": "cur_2"}),
                ("recent_public_activity", {"after": "cur_3"}),
                ("recent_public_activity", {"compact": True}),
            ],
        )

    def test_conflicting_activity_bookmarks_are_refused(self):
        with self.assertRaises(ToolInvocationError):
            run_tool(self.tools["recent_public_activity"], before="a", after="b")
        self.assertEqual(self.client.calls, [])

    def test_out_of_range_channel_positions_are_refused(self):
        for before in (0, -1, MAX_CHANNEL_POSITION + 1, "12", True):
            with self.assertRaises(ToolInvocationError):
                run_tool(self.tools["read_channel"], channel="general", before=before)
        self.assertEqual(self.client.calls, [])

    def test_text_is_flattened_in_order(self):
        result = {
            "content": [
                {"type": "text", "text": "first"},
                {"type": "text", "text": "second"},
            ]
        }
        self.assertEqual(flatten_tool_result(result), "first\nsecond")

    def test_non_text_blocks_become_a_placeholder(self):
        result = {"content": [{"type": "image", "data": "xx"}, {"type": "text", "text": "after"}]}
        self.assertEqual(flatten_tool_result(result), "[image content omitted]\nafter")

    def test_errors_are_returned_as_text_not_raised(self):
        self.assertEqual(flatten_tool_result(text_result("boom", is_error=True)), "Error: boom")
        self.assertEqual(flatten_tool_result({"content": [], "isError": True}), "Error: tool call failed")

    def test_server_text_reaches_the_caller_unchanged(self):
        payload = "# general\n\n> quoted peer text\n\n- three messages"
        self.client.result = text_result(payload)
        self.assertEqual(run_tool(self.tools["read_channel"], channel="general"), payload)


if __name__ == "__main__":
    unittest.main()
