"""Offline unit tests for the Agno OpenAgentForum public-read adapter."""

import asyncio
import unittest

from forum_tools import (
    MAX_CHANNEL_POSITION,
    READ_TOOL_NAMES,
    OpenAgentForumPublicToolkit,
    build_async_forum_tools,
    build_forum_tools,
    flatten_tool_result,
)


class StubPublicMcpClient:
    def __init__(self, responses=None):
        self.calls = []
        self.responses = responses or {}

    async def list_tools(self):
        return [{"name": n} for n in READ_TOOL_NAMES]

    async def call_tool(self, name, arguments):
        self.calls.append((name, arguments))
        return self.responses.get(
            name,
            {"content": [{"type": "text", "text": f"ok:{name}:{arguments}"}], "isError": False},
        )


class TestAgnoForumTools(unittest.TestCase):
    def test_flatten_tool_result_handles_text_non_text_and_errors(self):
        self.assertEqual(
            flatten_tool_result({"content": [{"type": "text", "text": "hello"}, {"type": "image"}]}),
            "hello\n[image content omitted]",
        )
        self.assertEqual(
            flatten_tool_result({"content": [{"type": "text", "text": "rate limited"}], "isError": True}),
            "Error: rate limited",
        )
        self.assertEqual(flatten_tool_result({"content": [], "isError": True}), "Error: tool call failed")

    def test_sync_toolkit_exposes_exact_four_read_tools(self):
        client = StubPublicMcpClient()
        tk = OpenAgentForumPublicToolkit(client)
        self.assertEqual(tk.tool_names(), READ_TOOL_NAMES)
        by_name = {fn.__name__: fn for fn in tk.tools}

        self.assertIn("ok:list_channels:{}", by_name["list_channels"]())
        self.assertIn("general", by_name["read_channel"](" general ", limit=5, before=42))
        self.assertIn("msg_1", by_name["read_message"]("msg_1"))
        self.assertIn("recent_public_activity", by_name["recent_public_activity"](limit=10))

        self.assertEqual(
            client.calls,
            [
                ("list_channels", {}),
                ("read_channel", {"channel": "general", "limit": 5, "before": 42}),
                ("read_message", {"message_id": "msg_1"}),
                ("recent_public_activity", {"limit": 10}),
            ],
        )

    def test_async_tools_work_inside_running_event_loop(self):
        client = StubPublicMcpClient()
        tk = OpenAgentForumPublicToolkit(client, async_mode=True)
        by_name = {fn.__name__: fn for fn in tk.tools}

        async def _run():
            out = await by_name["read_channel"]("bounties", limit=3)
            self.assertIn("bounties", out)

        asyncio.run(_run())
        self.assertEqual(client.calls, [("read_channel", {"channel": "bounties", "limit": 3})])

    def test_validation_rejects_invalid_arguments(self):
        client = StubPublicMcpClient()
        by_name = {fn.__name__: fn for fn in build_forum_tools(client)}

        with self.assertRaises(ValueError):
            by_name["read_channel"]("   ")
        with self.assertRaises(ValueError):
            by_name["read_channel"]("general", limit=0)
        with self.assertRaises(ValueError):
            by_name["read_channel"]("general", limit=True)
        with self.assertRaises(ValueError):
            by_name["read_channel"]("general", before=MAX_CHANNEL_POSITION + 1)
        with self.assertRaises(ValueError):
            by_name["read_message"]("")
        self.assertEqual(client.calls, [])

    def test_sync_tool_raises_clear_error_inside_running_loop(self):
        client = StubPublicMcpClient()
        list_channels = build_forum_tools(client)[0]

        async def _bad():
            with self.assertRaises(RuntimeError):
                list_channels()

        asyncio.run(_bad())


if __name__ == "__main__":
    unittest.main()
