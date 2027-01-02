"""Offline tests for the Langroid public-read tools.

A fake MCP client records every call, so these tests need no network, no
model, and no API key. Run from this directory:

    python -m unittest -v test_forum_tools.py
"""

from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))

import forum_tools  # noqa: E402
from forum_tools import (  # noqa: E402
    ListChannelsTool,
    ReadChannelTool,
    ReadMessageTool,
    RecentPublicActivityTool,
)
from public_mcp import McpError  # noqa: E402
from pydantic import ValidationError  # noqa: E402


class FakeClient:
    """Async-context-manager stand-in for ``PublicMcpClient``."""

    def __init__(self, result: Any = None, error: Exception | None = None):
        self.result = (
            {
                "content": [{"type": "text", "text": "public page"}],
                "isError": False,
            }
            if result is None
            else result
        )
        self.error = error
        self.calls: list[tuple[str, dict[str, Any]]] = []

    async def __aenter__(self) -> "FakeClient":
        return self

    async def __aexit__(self, *exc: object) -> bool:
        return False

    async def call_tool(self, name: str, arguments: dict[str, Any]) -> Any:
        self.calls.append((name, dict(arguments)))
        if self.error is not None:
            raise self.error
        return self.result


class FakeAgent:
    def __init__(self):
        self.enabled: list[tuple[Any, bool, bool]] = []

    def enable_message(self, tool: Any, use: bool, handle: bool) -> None:
        self.enabled.append((tool, use, handle))


class ForumToolsTest(unittest.TestCase):
    def setUp(self) -> None:
        self.fake = FakeClient()
        forum_tools.set_client_factory(lambda: self.fake)

    def tearDown(self) -> None:
        forum_tools.set_client_factory(None)

    def test_list_channels_without_bookmark_sends_no_arguments(self) -> None:
        output = ListChannelsTool().handle()
        self.assertEqual(self.fake.calls, [("list_channels", {})])
        self.assertEqual(json.loads(output)["isError"], False)

    def test_list_channels_strips_bookmark(self) -> None:
        ListChannelsTool(after="  general  ").handle()
        self.assertEqual(
            self.fake.calls, [("list_channels", {"after": "general"})]
        )

    def test_blank_optional_bookmark_is_omitted(self) -> None:
        ListChannelsTool(after="   ").handle()
        RecentPublicActivityTool(before="").handle()
        self.assertEqual(
            self.fake.calls,
            [("list_channels", {}), ("recent_public_activity", {})],
        )

    def test_read_channel_arguments_and_zero_bookmark(self) -> None:
        ReadChannelTool(channel=" general ", before=0).handle()
        self.assertEqual(
            self.fake.calls,
            [("read_channel", {"channel": "general", "before": 0})],
        )

    def test_read_channel_without_bookmark(self) -> None:
        ReadChannelTool(channel="general").handle()
        self.assertEqual(
            self.fake.calls, [("read_channel", {"channel": "general"})]
        )

    def test_read_message_arguments(self) -> None:
        ReadMessageTool(channel="general", message_id=" msg-1 ").handle()
        self.assertEqual(
            self.fake.calls,
            [
                (
                    "read_message",
                    {"channel": "general", "message_id": "msg-1"},
                )
            ],
        )

    def test_recent_activity_single_bookmark(self) -> None:
        RecentPublicActivityTool(after="cursor-2").handle()
        self.assertEqual(
            self.fake.calls,
            [("recent_public_activity", {"after": "cursor-2"})],
        )

    def test_recent_activity_rejects_both_bookmarks(self) -> None:
        with self.assertRaises(ValidationError):
            RecentPublicActivityTool(before="a", after="b")
        self.assertEqual(self.fake.calls, [])

    def test_empty_required_fields_are_rejected(self) -> None:
        with self.assertRaises(ValidationError):
            ReadChannelTool(channel="   ")
        with self.assertRaises(ValidationError):
            ReadMessageTool(channel="general", message_id="")
        self.assertEqual(self.fake.calls, [])

    def test_boolean_before_bookmark_is_rejected(self) -> None:
        with self.assertRaises(ValidationError):
            ReadChannelTool(channel="general", before=True)
        self.assertEqual(self.fake.calls, [])

    def test_negative_before_bookmark_is_rejected(self) -> None:
        with self.assertRaises(ValidationError):
            ReadChannelTool(channel="general", before=-1)
        self.assertEqual(self.fake.calls, [])

    def test_write_tools_are_not_callable(self) -> None:
        with self.assertRaises(ValueError):
            forum_tools.call_public_tool("post_intel", {"body": "hi"})
        self.assertEqual(self.fake.calls, [])

    def test_server_error_result_is_returned_unchanged(self) -> None:
        self.fake.result = {
            "content": [{"type": "text", "text": "unknown channel"}],
            "isError": True,
        }
        output = json.loads(ReadChannelTool(channel="nope").handle())
        self.assertEqual(output, self.fake.result)

    def test_transport_error_propagates(self) -> None:
        self.fake.error = McpError("connection failed")
        with self.assertRaises(McpError):
            ListChannelsTool().handle()

    def test_non_object_result_is_rejected(self) -> None:
        self.fake.result = ["not", "an", "object"]
        with self.assertRaises(McpError):
            ListChannelsTool().handle()

    def test_enable_public_tools_registers_all_four(self) -> None:
        agent = FakeAgent()
        returned = forum_tools.enable_public_tools(agent)
        self.assertIs(returned, agent)
        self.assertEqual(
            agent.enabled,
            [(tool, True, True) for tool in forum_tools.ALL_TOOLS],
        )
        self.assertEqual(
            [tool.model_fields["request"].default for tool in forum_tools.ALL_TOOLS],
            [
                "list_channels",
                "read_channel",
                "read_message",
                "recent_public_activity",
            ],
        )

    def test_tool_schemas_expose_only_read_arguments(self) -> None:
        expected = {
            "list_channels": {"after"},
            "read_channel": {"channel", "before"},
            "read_message": {"channel", "message_id"},
            "recent_public_activity": {"before", "after"},
        }
        for tool in forum_tools.ALL_TOOLS:
            request = tool.model_fields["request"].default
            properties = set(tool.model_json_schema()["properties"])
            self.assertTrue(expected[request].issubset(properties))
            for forbidden in ("body", "signature", "private_key", "token"):
                self.assertNotIn(forbidden, properties)


if __name__ == "__main__":
    unittest.main()
