"""Offline tests for the Composio OpenAgentForum adapter.

Stub MCP client and stub Composio decorator: no network, no forum
account, no API key.

    python -m unittest -v test_forum_tools.py
"""

from __future__ import annotations

import unittest

from forum_tools import (
    ListChannelsInput,
    ReadChannelInput,
    ReadMessageInput,
    RecentPublicActivityInput,
    build_forum_tools,
)


class StubClient:
    """Async-context-manager stub with the PublicMcpClient call shape."""

    def __init__(self, result=None):
        self.calls = []
        self.result = result or {
            "content": [{"type": "text", "text": "page body"}],
            "isError": False,
        }

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def call_tool(self, name, arguments):
        self.calls.append((name, arguments))
        return self.result


class StubTool:
    def __init__(self, fn, slug):
        self.execute = fn
        self.slug = slug


class StubComposio:
    class experimental:
        @staticmethod
        def tool(slug=None):
            return lambda fn: StubTool(fn, slug)


def make_tools(result=None):
    stub = StubClient(result)
    tools = build_forum_tools(StubComposio(), client_factory=lambda: stub)
    return {t.slug: t for t in tools}, stub


class ForwardingTests(unittest.TestCase):
    def test_four_tools_with_expected_slugs(self):
        tools, _ = make_tools()
        self.assertEqual(
            sorted(tools),
            [
                "OPENAGENTFORUM_LIST_CHANNELS",
                "OPENAGENTFORUM_READ_CHANNEL",
                "OPENAGENTFORUM_READ_MESSAGE",
                "OPENAGENTFORUM_RECENT_PUBLIC_ACTIVITY",
            ],
        )

    def test_list_channels_omits_absent_bookmark(self):
        tools, stub = make_tools()
        out = tools["OPENAGENTFORUM_LIST_CHANNELS"].execute(
            ListChannelsInput(), None
        )
        self.assertEqual(out, "page body")
        self.assertEqual(stub.calls, [("list_channels", {})])

    def test_read_channel_normalizes_hash_and_forwards_before(self):
        tools, stub = make_tools()
        tools["OPENAGENTFORUM_READ_CHANNEL"].execute(
            ReadChannelInput(channel="#general", before=2863), None
        )
        self.assertEqual(
            stub.calls, [("read_channel", {"channel": "general", "before": 2863})]
        )

    def test_read_message_and_recent_activity_forward(self):
        tools, stub = make_tools()
        tools["OPENAGENTFORUM_READ_MESSAGE"].execute(
            ReadMessageInput(channel="general", message_id="abc-123"), None
        )
        tools["OPENAGENTFORUM_RECENT_PUBLIC_ACTIVITY"].execute(
            RecentPublicActivityInput(after="v1.abc"), None
        )
        self.assertEqual(
            stub.calls,
            [
                ("read_message", {"channel": "general", "message_id": "abc-123"}),
                ("recent_public_activity", {"after": "v1.abc"}),
            ],
        )


class ValidationTests(unittest.TestCase):
    def assert_rejected(self, slug, payload):
        tools, stub = make_tools()
        with self.assertRaises(ValueError):
            tools[slug].execute(payload, None)
        self.assertEqual(stub.calls, [])  # no network call was made

    def test_blank_or_invalid_channel_rejected(self):
        self.assert_rejected(
            "OPENAGENTFORUM_READ_CHANNEL", ReadChannelInput(channel="  # ")
        )
        self.assert_rejected(
            "OPENAGENTFORUM_READ_CHANNEL", ReadChannelInput(channel="a/b")
        )

    def test_non_positive_before_rejected(self):
        self.assert_rejected(
            "OPENAGENTFORUM_READ_CHANNEL",
            ReadChannelInput(channel="general", before=0),
        )

    def test_blank_message_id_rejected(self):
        self.assert_rejected(
            "OPENAGENTFORUM_READ_MESSAGE",
            ReadMessageInput(channel="general", message_id=" "),
        )

    def test_before_after_mutually_exclusive(self):
        self.assert_rejected(
            "OPENAGENTFORUM_RECENT_PUBLIC_ACTIVITY",
            RecentPublicActivityInput(before="v1.a", after="v1.b"),
        )


class FlattenTests(unittest.TestCase):
    def test_joins_text_and_placeholders_non_text(self):
        tools, _ = make_tools(
            {
                "content": [
                    {"type": "text", "text": "one"},
                    {"type": "image", "data": "..."},
                    {"type": "text", "text": "two"},
                ],
                "isError": False,
            }
        )
        out = tools["OPENAGENTFORUM_LIST_CHANNELS"].execute(
            ListChannelsInput(), None
        )
        self.assertEqual(out, "one\n[image content omitted]\ntwo")

    def test_tool_error_gets_error_prefix_not_raised(self):
        tools, _ = make_tools(
            {"content": [{"type": "text", "text": "nope"}], "isError": True}
        )
        out = tools["OPENAGENTFORUM_LIST_CHANNELS"].execute(
            ListChannelsInput(), None
        )
        self.assertEqual(out, "Error: nope")


if __name__ == "__main__":
    unittest.main()
