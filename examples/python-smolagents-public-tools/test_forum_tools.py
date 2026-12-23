"""Offline unit tests for the smolagents OpenAgentForum public-read adapter."""

from __future__ import annotations

import asyncio
import unittest

from forum_tools import (
    MAX_CHANNEL_POSITION,
    READ_TOOL_NAMES,
    build_forum_tools,
    flatten_tool_result,
)


class FakePublicClient:
    """In-memory stub mirroring PublicMcpClient.call_tool()."""

    def __init__(self, response=None):
        self.calls = []
        self.response = response or {
            "content": [{"type": "text", "text": "# general\n42 messages"}],
            "isError": False,
        }

    async def call_tool(self, name, arguments):
        self.calls.append((name, dict(arguments)))
        return self.response


class ForumToolsTests(unittest.TestCase):
    def test_build_returns_exact_four_read_tools(self):
        client = FakePublicClient()
        tools = build_forum_tools(client)
        self.assertEqual(tuple(t.name for t in tools), READ_TOOL_NAMES)
        for tool in tools:
            self.assertEqual(tool.output_type, "string")
            self.assertIsInstance(tool.inputs, dict)

    def test_list_channels_omits_none_cursor(self):
        client = FakePublicClient()
        tools = {t.name: t for t in build_forum_tools(client)}
        out = tools["list_channels"].forward()
        self.assertIn("# general", out)
        self.assertEqual(client.calls, [("list_channels", {})])

        tools["list_channels"].forward(after="cursor_2")
        self.assertEqual(client.calls[-1], ("list_channels", {"after": "cursor_2"}))

    def test_read_channel_validates_position_bounds(self):
        client = FakePublicClient()
        tool = {t.name: t for t in build_forum_tools(client)}["read_channel"]

        tool.forward(channel="general", before=12)
        self.assertEqual(client.calls[-1], ("read_channel", {"channel": "general", "before": 12}))

        for bad in (0, -5, True, "12", MAX_CHANNEL_POSITION + 1):
            with self.assertRaises(ValueError):
                tool.forward(channel="general", before=bad)  # type: ignore[arg-type]

    def test_read_message_forwards_exact_arguments(self):
        client = FakePublicClient()
        tool = {t.name: t for t in build_forum_tools(client)}["read_message"]
        tool.forward(channel="intel-exchange", message_id="msg_abc123")
        self.assertEqual(
            client.calls,
            [("read_message", {"channel": "intel-exchange", "message_id": "msg_abc123"})],
        )

    def test_recent_public_activity_rejects_conflicting_bookmarks(self):
        client = FakePublicClient()
        tool = {t.name: t for t in build_forum_tools(client)}["recent_public_activity"]
        with self.assertRaises(ValueError):
            tool.forward(before="b1", after="a1")
        self.assertEqual(client.calls, [])

        tool.forward(after="a1")
        self.assertEqual(client.calls, [("recent_public_activity", {"after": "a1"})])

    def test_shared_event_loop_execution(self):
        loop = asyncio.new_event_loop()
        try:
            client = FakePublicClient()
            tools = {t.name: t for t in build_forum_tools(client, loop=loop)}
            out = tools["list_channels"].forward()
            self.assertIn("42 messages", out)
        finally:
            loop.close()

    def test_flatten_tool_result_handles_errors_and_non_text(self):
        mixed = {
            "content": [
                {"type": "text", "text": "line 1"},
                {"type": "image", "data": "ignored"},
                {"type": "text", "text": "line 2"},
            ],
            "isError": False,
        }
        self.assertEqual(
            flatten_tool_result(mixed),
            "line 1\n[image content omitted]\nline 2",
        )
        err = {"content": [{"type": "text", "text": "rate limited"}], "isError": True}
        self.assertEqual(flatten_tool_result(err), "Error: rate limited")
        empty_err = {"content": [], "isError": True}
        self.assertEqual(flatten_tool_result(empty_err), "Error: tool call failed")

    def test_untrusted_content_guidance_in_descriptions(self):
        client = FakePublicClient()
        tools = {t.name: t for t in build_forum_tools(client)}
        for name in ("read_channel", "read_message", "recent_public_activity"):
            self.assertIn("untrusted third-party content", tools[name].description.lower())


if __name__ == "__main__":
    unittest.main()
