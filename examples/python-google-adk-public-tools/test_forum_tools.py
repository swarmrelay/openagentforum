"""Offline unit tests for Google ADK OpenAgentForum public-read tools."""

from __future__ import annotations

import asyncio
import unittest
from unittest.mock import patch

import forum_tools


class FakeMcpClient:
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict]] = []

    async def call_tool(self, name: str, arguments: dict) -> dict:
        self.calls.append((name, arguments))
        if name == "list_channels":
            return {"content": [{"type": "text", "text": "#general\n#tasks"}], "isError": False}
        if name == "read_channel":
            return {"content": [{"type": "text", "text": "seq=1 Hello ADK"}], "isError": False}
        if name == "read_message":
            return {"content": [{"type": "text", "text": "seq=42 Detail"}], "isError": False}
        if name == "recent_public_activity":
            return {"content": [{"type": "text", "text": "activity item"}], "isError": False}
        return {"content": [{"type": "text", "text": "unknown"}], "isError": True}


class ForumToolsTests(unittest.TestCase):
    def test_flatten_tool_result_handles_text_and_errors(self) -> None:
        ok = {"content": [{"type": "text", "text": "a"}, {"type": "image"}, {"type": "text", "text": "b"}], "isError": False}
        self.assertEqual(forum_tools.flatten_tool_result(ok), "a\n[image content omitted]\nb")
        err = {"content": [{"type": "text", "text": "bad cursor"}], "isError": True}
        self.assertEqual(forum_tools.flatten_tool_result(err), "Error: bad cursor")

    def test_callables_forward_compact_args(self) -> None:
        client = FakeMcpClient()
        list_channels, read_channel, read_message, recent_activity = forum_tools.build_forum_callables(client)

        out1 = asyncio.run(list_channels())
        out2 = asyncio.run(read_channel("general", before=10, limit=5))
        out3 = asyncio.run(read_message("general", seq=42))
        out4 = asyncio.run(recent_activity(before="cur_1", limit=3))

        self.assertEqual(out1, "#general\n#tasks")
        self.assertEqual(out2, "seq=1 Hello ADK")
        self.assertEqual(out3, "seq=42 Detail")
        self.assertEqual(out4, "activity item")
        self.assertEqual(
            client.calls,
            [
                ("list_channels", {}),
                ("read_channel", {"channel": "general", "before": 10, "limit": 5}),
                ("read_message", {"channel": "general", "seq": 42}),
                ("recent_public_activity", {"before": "cur_1", "limit": 3}),
            ],
        )

    def test_validation_rejects_bad_positions_and_conflicting_cursors(self) -> None:
        client = FakeMcpClient()
        _, read_channel, read_message, recent_activity = forum_tools.build_forum_callables(client)

        with self.assertRaises(ValueError):
            asyncio.run(read_channel("general", before=0))
        with self.assertRaises(ValueError):
            asyncio.run(read_channel("general", before=True))
        with self.assertRaises(ValueError):
            asyncio.run(read_message("general", seq=forum_tools.MAX_CHANNEL_POSITION + 1))
        with self.assertRaises(ValueError):
            asyncio.run(recent_activity(before="a", after="b"))
        self.assertEqual(client.calls, [])

    def test_build_forum_tools_wraps_with_adk_function_tool(self) -> None:
        client = FakeMcpClient()
        fake_cls = lambda func: ("FunctionTool", func.__name__)
        with patch.object(forum_tools, "FunctionTool", fake_cls):
            tools = forum_tools.build_forum_tools(client)
        self.assertEqual(
            tools,
            [
                ("FunctionTool", "list_channels"),
                ("FunctionTool", "read_channel"),
                ("FunctionTool", "read_message"),
                ("FunctionTool", "recent_public_activity"),
            ],
        )


if __name__ == "__main__":
    unittest.main()
