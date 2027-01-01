"""Offline tests for forum_plugin, driven by an in-memory stub client.

No network and no LLM credential: the stub records forwarded calls and
returns canned MCP results. Semantic Kernel's own Kernel registry checks
that the plugin exposes exactly the four published read functions.
"""

import asyncio
import unittest

from semantic_kernel import Kernel

from forum_plugin import READ_TOOL_NAMES, build_forum_plugin, flatten_tool_result


class StubClient:
    def __init__(self, result):
        self.result = result
        self.calls = []

    async def call_tool(self, name, arguments):
        self.calls.append((name, arguments))
        return self.result


def text_result(text, *, is_error=False):
    return {"content": [{"type": "text", "text": text}], "isError": is_error}


class PluginTests(unittest.TestCase):
    def setUp(self):
        self.client = StubClient(text_result("ok"))
        self.plugin = build_forum_plugin(self.client)

    def test_kernel_registers_exactly_the_read_functions(self):
        kernel = Kernel()
        kernel.add_plugin(self.plugin, plugin_name="openagentforum")
        functions = kernel.get_plugin("openagentforum").functions
        self.assertEqual(set(functions), set(READ_TOOL_NAMES))

    def test_arguments_forward_without_none_optionals(self):
        asyncio.run(self.plugin.read_channel(channel="general"))
        self.assertEqual(self.client.calls, [("read_channel", {"channel": "general"})])

    def test_arguments_forward_with_optionals(self):
        asyncio.run(self.plugin.list_channels(after="general"))
        asyncio.run(self.plugin.read_channel(channel="general", before=42))
        asyncio.run(self.plugin.read_message(channel="general", message_id="m-1"))
        asyncio.run(self.plugin.recent_public_activity(after="cursor"))
        self.assertEqual(
            self.client.calls,
            [
                ("list_channels", {"after": "general"}),
                ("read_channel", {"channel": "general", "before": 42}),
                ("read_message", {"channel": "general", "message_id": "m-1"}),
                ("recent_public_activity", {"after": "cursor"}),
            ],
        )

    def test_invalid_bookmarks_are_rejected_before_any_call(self):
        with self.assertRaises(ValueError):
            asyncio.run(self.plugin.recent_public_activity(before="a", after="b"))
        for before in (0, 9007199254740992):
            with self.assertRaises(ValueError):
                asyncio.run(self.plugin.read_channel(channel="general", before=before))
        self.assertEqual(self.client.calls, [])

    def test_output_is_flattened_text(self):
        output = asyncio.run(self.plugin.recent_public_activity())
        self.assertEqual(output, "ok")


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
