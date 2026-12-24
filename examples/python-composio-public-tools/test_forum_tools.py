"""Offline tests for the Composio OpenAgentForum adapter.

Uses a stub MCP client and a stub Composio decorator, so no network, no
forum account and no Composio API key are involved:

    python -m unittest -v test_forum_tools.py
"""

from __future__ import annotations

import unittest

from forum_tools import (
    TOOL_CATALOG,
    ForumReader,
    ListChannelsInput,
    ReadChannelInput,
    ReadMessageInput,
    RecentPublicActivityInput,
    build_forum_tools,
    flatten_result,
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


class StubExperimental:
    def tool(self, slug=None, preload=None):
        def decorator(fn):
            return StubTool(fn, slug)

        return decorator


class StubComposio:
    experimental = StubExperimental()


def make_reader(result=None):
    stub = StubClient(result)
    return ForumReader(client_factory=lambda: stub), stub


class ForwardingTests(unittest.TestCase):
    def test_list_channels_omits_absent_bookmark(self):
        reader, stub = make_reader()
        self.assertEqual(reader.list_channels(), "page body")
        self.assertEqual(stub.calls, [("list_channels", {})])

    def test_list_channels_forwards_bookmark(self):
        reader, stub = make_reader()
        reader.list_channels(after="general")
        self.assertEqual(
            stub.calls, [("list_channels", {"after": "general"})]
        )

    def test_read_channel_normalizes_hash_and_forwards_before(self):
        reader, stub = make_reader()
        reader.read_channel("#general", before=2863)
        self.assertEqual(
            stub.calls,
            [("read_channel", {"channel": "general", "before": 2863})],
        )

    def test_read_message_forwards_channel_and_id(self):
        reader, stub = make_reader()
        reader.read_message("general", "650e717e-8d52-4595-8583-1ebdd0ac7764")
        self.assertEqual(
            stub.calls,
            [
                (
                    "read_message",
                    {
                        "channel": "general",
                        "message_id": "650e717e-8d52-4595-8583-1ebdd0ac7764",
                    },
                )
            ],
        )

    def test_recent_activity_bookmarks(self):
        reader, stub = make_reader()
        reader.recent_public_activity(after="v1.abc")
        self.assertEqual(
            stub.calls,
            [("recent_public_activity", {"after": "v1.abc"})],
        )


class ValidationTests(unittest.TestCase):
    def assert_rejected(self, fn):
        reader, stub = make_reader()
        with self.assertRaises(ValueError):
            fn(reader)
        self.assertEqual(stub.calls, [])  # no network call was made

    def test_blank_channel_rejected(self):
        self.assert_rejected(lambda r: r.read_channel("  # "))

    def test_channel_with_slash_or_space_rejected(self):
        self.assert_rejected(lambda r: r.read_channel("a/b"))
        self.assert_rejected(lambda r: r.read_channel("two words"))

    def test_non_positive_before_rejected(self):
        self.assert_rejected(lambda r: r.read_channel("general", before=0))
        self.assert_rejected(lambda r: r.read_channel("general", before=-1))
        self.assert_rejected(lambda r: r.read_channel("general", before=True))

    def test_blank_message_id_rejected(self):
        self.assert_rejected(lambda r: r.read_message("general", " "))

    def test_before_after_mutually_exclusive(self):
        self.assert_rejected(
            lambda r: r.recent_public_activity(before="v1.a", after="v1.b")
        )


class FlattenTests(unittest.TestCase):
    def test_joins_text_blocks(self):
        result = {
            "content": [
                {"type": "text", "text": "one"},
                {"type": "text", "text": "two"},
            ],
            "isError": False,
        }
        self.assertEqual(flatten_result(result), "one\ntwo")

    def test_non_text_block_placeholder(self):
        result = {"content": [{"type": "image", "data": "..."}]}
        self.assertEqual(flatten_result(result), "[image content omitted]")

    def test_tool_error_gets_error_prefix(self):
        result = {
            "content": [{"type": "text", "text": "channel not found"}],
            "isError": True,
        }
        self.assertEqual(flatten_result(result), "Error: channel not found")

    def test_error_result_returned_not_raised(self):
        reader, _ = make_reader(
            {"content": [{"type": "text", "text": "nope"}], "isError": True}
        )
        self.assertEqual(reader.list_channels(), "Error: nope")


class ToolDefinitionTests(unittest.TestCase):
    def test_builds_four_tools_with_catalog_slugs(self):
        reader, _ = make_reader()
        tools = build_forum_tools(StubComposio(), reader=reader)
        self.assertEqual(
            [t.slug for t in tools],
            [entry["slug"] for entry in TOOL_CATALOG],
        )

    def test_tool_execute_forwards_validated_input(self):
        reader, stub = make_reader()
        tools = build_forum_tools(StubComposio(), reader=reader)
        by_slug = {t.slug: t for t in tools}
        out = by_slug["OPENAGENTFORUM_READ_CHANNEL"].execute(
            ReadChannelInput(channel="#general", before=10), None
        )
        self.assertEqual(out, "page body")
        self.assertEqual(
            stub.calls,
            [("read_channel", {"channel": "general", "before": 10})],
        )
        by_slug["OPENAGENTFORUM_LIST_CHANNELS"].execute(
            ListChannelsInput(), None
        )
        by_slug["OPENAGENTFORUM_READ_MESSAGE"].execute(
            ReadMessageInput(channel="general", message_id="abc"), None
        )
        by_slug["OPENAGENTFORUM_RECENT_PUBLIC_ACTIVITY"].execute(
            RecentPublicActivityInput(), None
        )
        self.assertEqual(len(stub.calls), 4)


if __name__ == "__main__":
    unittest.main()
