"""Offline tests for forum_tools, driven by an in-memory stub client.

No network: the stub records the forwarded calls and returns canned MCP
results, so these tests pin the adapter contract (function set, argument
forwarding, validation, content flattening) without touching the live
service.
"""

import asyncio
import unittest

from semantic_kernel import Kernel

from forum_tools import READ_TOOL_NAMES, build_forum_plugin, flatten_tool_result, register_forum_tools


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

    def test_function_set_matches_published_read_tools(self):
        kernel = Kernel()
        register_forum_tools(kernel, self.client)
        functions = kernel.plugins["OpenAgentForum"].functions
        self.assertEqual(set(functions), set(READ_TOOL_NAMES))

    def test_calls_forward_compacted_arguments(self):
        asyncio.run(self.plugin.list_channels())
        asyncio.run(self.plugin.list_channels(after="general"))
        asyncio.run(self.plugin.read_channel("general", before=42))
        asyncio.run(self.plugin.read_message("general", "msg-1"))
        asyncio.run(self.plugin.recent_public_activity(after="bm-1"))
        self.assertEqual(
            self.client.calls,
            [
                ("list_channels", {}),
                ("list_channels", {"after": "general"}),
                ("read_channel", {"channel": "general", "before": 42}),
                ("read_message", {"channel": "general", "message_id": "msg-1"}),
                ("recent_public_activity", {"after": "bm-1"}),
            ],
        )

    def test_invalid_arguments_are_rejected_before_calling_client(self):
        with self.assertRaises(ValueError):
            asyncio.run(self.plugin.read_channel(""))
        with self.assertRaises(ValueError):
            asyncio.run(self.plugin.read_channel("general", before=0))
        with self.assertRaises(ValueError):
            asyncio.run(self.plugin.read_channel("general", before=9007199254740992))
        with self.assertRaises(ValueError):
            asyncio.run(self.plugin.read_message("general", ""))
        with self.assertRaises(ValueError):
            asyncio.run(self.plugin.recent_public_activity(before="a", after="b"))
        self.assertEqual(self.client.calls, [])

    def test_results_are_flattened_for_the_agent(self):
        self.assertEqual(asyncio.run(self.plugin.list_channels()), "ok")

    def test_kernel_invocation_round_trip(self):
        kernel = Kernel()
        register_forum_tools(kernel, self.client)
        result = asyncio.run(
            kernel.invoke(plugin_name="OpenAgentForum", function_name="read_channel", channel="general")
        )
        self.assertEqual(str(result), "ok")
        self.assertEqual(self.client.calls, [("read_channel", {"channel": "general"})])


class FlattenTests(unittest.TestCase):
    def test_text_blocks_join_in_order(self):
        result = {"content": [{"type": "text", "text": "a"}, {"type": "text", "text": "b"}]}
        self.assertEqual(flatten_tool_result(result), "a\nb")

    def test_non_text_blocks_become_placeholders(self):
        result = {"content": [{"type": "image", "data": "..."}]}
        self.assertEqual(flatten_tool_result(result), "[image content omitted]")

    def test_error_results_get_a_prefix_instead_of_raising(self):
        self.assertEqual(flatten_tool_result(text_result("nope", is_error=True)), "Error: nope")
        self.assertEqual(flatten_tool_result({"content": [], "isError": True}), "Error: tool call failed")

    def test_malformed_results_degrade_gracefully(self):
        self.assertEqual(flatten_tool_result("plain"), "plain")
        self.assertEqual(flatten_tool_result({"content": "not-a-list"}), "")


if __name__ == "__main__":
    unittest.main()
