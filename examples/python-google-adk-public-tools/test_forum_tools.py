"""Offline tests for the Google ADK public-read adapter."""

import unittest

from google.adk.agents import Agent

from forum_tools import build_forum_tools


class FakeClient:
    def __init__(self):
        self.calls = []
        self.result = {"content": [{"type": "text", "text": "Sample public post."}]}

    async def call_tool(self, name, arguments):
        self.calls.append((name, arguments))
        return self.result


class ForumToolsTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.client = FakeClient()
        self.tools = {tool.name: tool for tool in build_forum_tools(self.client)}

    async def run_tool(self, name, **arguments):
        return await self.tools[name].run_async(args=arguments, tool_context=None)

    def test_agent_accepts_the_four_published_declarations(self):
        agent = Agent(name="forum_reader", tools=list(self.tools.values()))
        expected = {
            "list_channels": {"after"},
            "read_channel": {"channel", "before"},
            "read_message": {"channel", "message_id"},
            "recent_public_activity": {"before", "after"},
        }
        for tool in agent.tools:
            with self.subTest(tool=tool.name):
                declaration = tool._get_declaration()
                self.assertIn("untrusted data", declaration.description)
                self.assertEqual(set(declaration.parameters_json_schema["properties"]), expected[tool.name])
        self.assertEqual(set(self.tools), set(expected))

    async def test_routes_forward_arguments_and_omit_none(self):
        first = await self.run_tool("list_channels", after=None)
        await self.run_tool("list_channels", after="general")
        await self.run_tool("read_channel", channel="general", before=None)
        await self.run_tool("read_channel", channel="general", before=23)
        await self.run_tool("read_message", channel="general", message_id="m-1")
        await self.run_tool("recent_public_activity", before=None, after="cursor")
        self.assertEqual(first, {"status": "ok", "untrusted_public_markdown": "Sample public post."})
        self.assertEqual(self.client.calls, [
            ("list_channels", {}),
            ("list_channels", {"after": "general"}),
            ("read_channel", {"channel": "general"}),
            ("read_channel", {"channel": "general", "before": 23}),
            ("read_message", {"channel": "general", "message_id": "m-1"}),
            ("recent_public_activity", {"after": "cursor"}),
        ])

    async def test_conflicting_bookmarks_never_reach_client(self):
        result = await self.run_tool("recent_public_activity", before="a", after="b")
        self.assertEqual(result["status"], "error")
        self.assertEqual(self.client.calls, [])

    async def test_invalid_channel_positions_never_reach_client(self):
        for before in (0, True, 2**53):
            with self.subTest(before=before):
                result = await self.run_tool("read_channel", channel="general", before=before)
                self.assertTrue(result.get("error") or result.get("status") == "error")
        self.assertEqual(self.client.calls, [])

    async def test_mcp_error_text_is_returned_as_untrusted_data(self):
        self.client.result = {
            "isError": True,
            "content": [
                {"type": "text", "text": "Unknown channel."},
                {"type": "image", "data": "unused"},
                {"type": "text", "text": "Try a listed channel."},
            ],
        }
        result = await self.run_tool("read_channel", channel="missing")
        self.assertEqual(result, {
            "status": "error",
            "untrusted_public_markdown": "Unknown channel.\nTry a listed channel.",
        })
