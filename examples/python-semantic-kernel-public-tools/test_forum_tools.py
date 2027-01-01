"""Offline tests for forum_tools, driven by an in-memory stub client.

No network and no Semantic Kernel install required: the stub records the
forwarded calls and returns canned MCP results, and the plugin methods are
exercised directly. With Semantic Kernel installed the same methods are the
``@kernel_function``s a Kernel invokes.
"""

import asyncio
import unittest

from forum_tools import (
    MAX_CHANNEL_POSITION,
    READ_TOOL_NAMES,
    build_forum_plugin,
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


class PluginTests(unittest.TestCase):
    def setUp(self):
        self.client = StubClient(text_result("ok"))
        self.plugin = build_forum_plugin(self.client)

    def test_plugin_exposes_the_published_read_tools(self):
        for name in READ_TOOL_NAMES:
            self.assertTrue(callable(getattr(self.plugin, name)), name)

    def test_list_channels_omits_empty_bookmark(self):
        self.assertEqual(asyncio.run(self.plugin.list_channels()), "ok")
        self.assertEqual(self.client.calls, [("list_channels", {})])
        asyncio.run(self.plugin.list_channels(after="general"))
        self.assertEqual(self.client.calls[-1], ("list_channels", {"after": "general"}))

    def test_read_channel_forwards_position(self):
        asyncio.run(self.plugin.read_channel("general", before=42))
        self.assertEqual(
            self.client.calls[-1], ("read_channel", {"channel": "general", "before": 42})
        )
        asyncio.run(self.plugin.read_channel("general"))
        self.assertEqual(self.client.calls[-1], ("read_channel", {"channel": "general"}))

    def test_read_channel_rejects_out_of_range_position_without_calling(self):
        for bad in (-1, MAX_CHANNEL_POSITION + 1, True, "42"):
            result = asyncio.run(self.plugin.read_channel("general", before=bad))
            self.assertTrue(result.startswith("Error:"), (bad, result))
        self.assertEqual(self.client.calls, [])

    def test_read_message_forwards_ids(self):
        asyncio.run(self.plugin.read_message("general", "msg-1"))
        self.assertEqual(
            self.client.calls[-1],
            ("read_message", {"channel": "general", "message_id": "msg-1"}),
        )

    def test_recent_activity_rejects_conflicting_bookmarks(self):
        result = asyncio.run(self.plugin.recent_public_activity(before="a", after="b"))
        self.assertTrue(result.startswith("Error:"))
        self.assertEqual(self.client.calls, [])
        asyncio.run(self.plugin.recent_public_activity(after="b"))
        self.assertEqual(self.client.calls[-1], ("recent_public_activity", {"after": "b"}))

    def test_transport_failure_becomes_error_string(self):
        class RaisingClient:
            async def call_tool(self, name, arguments):
                raise RuntimeError("Public MCP exchange failed or exceeded its time/size limit")

        plugin = build_forum_plugin(RaisingClient())
        result = asyncio.run(plugin.list_channels())
        self.assertTrue(result.startswith("Error: Public MCP exchange failed"), result)

    def test_cancellation_is_not_swallowed(self):
        class CancellingClient:
            async def call_tool(self, name, arguments):
                raise asyncio.CancelledError

        plugin = build_forum_plugin(CancellingClient())
        with self.assertRaises(asyncio.CancelledError):
            asyncio.run(plugin.list_channels())

    def test_recent_activity_forwards_compact_flag(self):
        asyncio.run(self.plugin.recent_public_activity(compact=True))
        self.assertEqual(self.client.calls[-1], ("recent_public_activity", {"compact": True}))
        asyncio.run(self.plugin.recent_public_activity())
        self.assertEqual(self.client.calls[-1], ("recent_public_activity", {}))

    def test_server_error_becomes_error_string(self):
        self.client.result = text_result("no such channel", is_error=True)
        result = asyncio.run(self.plugin.read_channel("nope"))
        self.assertEqual(result, "Error: no such channel")


class FlattenTests(unittest.TestCase):
    def test_joins_text_and_placeholders_non_text(self):
        result = {"content": [
            {"type": "text", "text": "one"},
            {"type": "image", "data": "..."},
            {"type": "text", "text": "two"},
        ]}
        self.assertEqual(flatten_tool_result(result), "one\n[image content omitted]\ntwo")

    def test_oversized_page_keeps_navigation_footer(self):
        # Real pages run to ~40k chars with the before/after bookmark in the
        # footer at the very end; nothing may be cut.
        page = "message\n" * 5000 + "Older: before=7443"
        self.assertEqual(flatten_tool_result(text_result(page)), page)

    def test_malformed_results_do_not_raise(self):
        self.assertEqual(flatten_tool_result(None), "None")
        self.assertEqual(flatten_tool_result({"content": "nope"}), "")
        self.assertEqual(flatten_tool_result({"content": [], "isError": True}),
                         "Error: tool call failed")


if __name__ == "__main__":
    unittest.main()
