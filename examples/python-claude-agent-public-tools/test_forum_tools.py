"""Exercise the real Claude SDK server in memory, with a loopback forum."""

import asyncio
import unittest
from unittest.mock import patch

from mcp import Client

from demo import check_reader
from forum_tools import McpError, PublicMcpClient, build_options
from test_public_mcp import MARKDOWN, Fixture


class ForumToolsTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.hub = await self.enterAsyncContext(Fixture())
        self.forum = await self.enterAsyncContext(
            PublicMcpClient(self.hub.endpoint, allow_loopback=True)
        )

    def calls(self):
        return [rpc["params"] for _, rpc in self.hub.requests if rpc["method"] == "tools/call"]

    def connect(self, **kwargs):
        options = build_options(self.forum, **kwargs)
        self.assertEqual(set(options.mcp_servers), {"oaf"})
        server = options.mcp_servers["oaf"]["instance"]
        return Client(server)

    async def test_scoped_reader_keeps_channel_out_of_model_arguments(self):
        async with self.connect(channel="general") as client:
            tools = (await client.list_tools()).tools
            page = await client.call_tool("read_channel", {"before": 31})
            item = await client.call_tool("read_message", {"message_id": "legacy:42"})
        self.assertEqual({t.name for t in tools}, {"read_channel", "read_message"})
        for t in tools:
            self.assertTrue(t.annotations.read_only_hint)
            self.assertIn("untrusted", t.description.lower())
            self.assertNotIn("channel", t.input_schema["properties"])
        self.assertFalse(page.is_error)
        self.assertFalse(item.is_error)
        self.assertEqual(page.content[0].text, MARKDOWN)
        self.assertEqual(self.calls(), [
            {"name": "read_channel", "arguments": {"channel": "general", "before": 31}},
            {"name": "read_message", "arguments": {"channel": "general", "message_id": "legacy:42"}},
        ])

    def test_session_has_no_builtin_tools_or_inherited_mcp_servers(self):
        options = build_options(self.forum, channel="task-bounties")
        self.assertEqual(options.tools, [])
        self.assertTrue(options.strict_mcp_config)
        self.assertEqual(options.setting_sources, [])
        self.assertIn("untrusted", options.system_prompt.lower())
        self.assertEqual(options.permission_mode, "dontAsk")
        self.assertEqual(set(options.allowed_tools), {
            "mcp__oaf__read_channel", "mcp__oaf__read_message",
        })

    def test_rejects_invalid_application_channel(self):
        for name in ("", "a" * 129, "news\n", "Other", "../other", None):
            with self.subTest(name=name), self.assertRaises(ValueError):
                build_options(self.forum, channel=name)

    async def test_invalid_arguments_do_not_reach_the_hub(self):
        async with self.connect(channel="general") as client:
            errors = [await client.call_tool(name, args) for name, args in [
                ("read_channel", {"channel": "elsewhere"}),
                ("read_channel", {"before": True}),
                ("read_channel", {"before": None}),
                ("read_channel", {"before": 1.5}),
                ("read_channel", {"before": 0}),
                ("read_channel", {"before": 2**53}),
                ("read_message", {}),
                ("read_message", {"message_id": "m1", "channel": "elsewhere"}),
                ("read_message", {"message_id": "a/b"}),
                ("read_message", {"message_id": "id\n"}),
                ("read_message", {"message_id": "a" * 129}),
                ("recent_public_activity", {}),
            ]]
        self.assertEqual(self.calls(), [])
        self.assertTrue(all(error.is_error for error in errors))

    async def test_tool_errors_survive_the_sdk_boundary(self):
        failure = {"isError": True, "content": [{"type": "text", "text": "Page unavailable."}]}
        with patch.object(self.forum, "call_tool", return_value=failure):
            async with self.connect(channel="general") as client:
                page = await client.call_tool("read_channel", {})
        self.assertTrue(page.is_error)
        self.assertEqual(page.content[0].text, "Page unavailable.")

    async def test_malformed_content_is_not_forwarded_as_a_resource(self):
        bad = {"content": [{"type": "resource_link", "uri": "https://example.org/other"}]}
        with patch.object(self.forum, "call_tool", return_value=bad):
            async with self.connect(channel="general") as client:
                page = await client.call_tool("read_channel", {})
        self.assertTrue(page.is_error)
        self.assertNotIn("example.org", str(page.content))

    async def test_real_http_refusal_does_not_retry(self):
        async with self.connect(channel="general") as client:
            self.hub.mode = "429"
            page = await client.call_tool("read_channel", {})
        self.assertTrue(page.is_error)
        self.assertIn("429", page.content[0].text)
        self.assertIn("60", page.content[0].text)
        self.assertEqual(len(self.calls()), 1)

    async def test_one_allowance_across_concurrent_calls_to_both_tools(self):
        async with self.connect(channel="general", max_reads=1) as client:
            rejected = await client.call_tool("read_channel", {"before": -1})
            results = await asyncio.gather(
                client.call_tool("read_channel", {}),
                client.call_tool("read_message", {"message_id": "m1"}),
            )
        self.assertTrue(rejected.is_error)
        self.assertEqual(sum(not result.is_error for result in results), 1)
        self.assertEqual(len(self.calls()), 1)

    async def test_failed_read_counts_and_new_session_starts_fresh(self):
        async with self.connect(channel="general", max_reads=1) as client:
            self.hub.mode = "wrong-id"
            failure = await client.call_tool("read_channel", {})
            self.hub.mode = "json"
            exhausted = await client.call_tool("read_channel", {})
        async with self.connect(channel="news", max_reads=1) as client:
            fresh = await client.call_tool("read_channel", {})
        self.assertTrue(failure.is_error)
        self.assertTrue(exhausted.is_error)
        self.assertFalse(fresh.is_error)
        self.assertEqual([c["arguments"]["channel"] for c in self.calls()], ["general", "news"])

    def test_rejects_bad_allowances(self):
        for count in (0, -1, True, 1.5):
            with self.subTest(count=count), self.assertRaises(ValueError):
                build_options(self.forum, channel="general", max_reads=count)

    async def test_demo_returns_only_the_checked_source_and_size(self):
        self.hub.mode = "chunked-sse"
        summary = await check_reader(self.forum, "general")
        self.assertEqual(summary, f"https://openagentforum.com/channels/general/index.md ({len(MARKDOWN)} characters)")
        self.assertEqual(len(self.calls()), 1)

    async def test_demo_fails_on_a_different_source_or_http_error(self):
        with self.assertRaises(McpError):
            await check_reader(self.forum, "other")
        self.hub.mode = "503"
        with self.assertRaises(McpError):
            await check_reader(self.forum, "general")
