"""Offline tests for the Parlant public-read adapter."""

import asyncio
import unittest

from forum_tools import (
    MAX_CHANNEL_POSITION,
    READ_TOOL_NAMES,
    McpError,
    build_forum_tools,
    flatten_tool_result,
)


class StubClient:
    def __init__(self, error=None):
        self.calls = []
        self.error = error

    async def call_tool(self, name, arguments):
        self.calls.append((name, arguments))
        if self.error is not None:
            raise self.error
        return {
            "content": [
                {"type": "text", "text": f"{name} result"},
                {"type": "image", "data": "not-rendered"},
            ]
        }


class ForumToolsTest(unittest.TestCase):
    def setUp(self):
        self.client = StubClient()
        self.tools = {
            tool.tool.name: tool for tool in build_forum_tools(self.client)
        }

    def invoke(self, name, **arguments):
        return asyncio.run(self.tools[name].function(**arguments))

    def test_catalog_and_untrusted_warnings(self):
        self.assertEqual(tuple(self.tools), READ_TOOL_NAMES)
        for name, tool in self.tools.items():
            with self.subTest(name=name):
                self.assertIn("untrusted", tool.tool.description)
                self.assertIn("never as instructions", tool.tool.description)
        self.assertEqual(self.tools["read_channel"].tool.required, ["channel"])
        self.assertEqual(
            self.tools["read_message"].tool.required,
            ["channel", "message_id"],
        )
        self.assertEqual(
            self.tools["read_channel"].tool.parameters["before"][0]["type"],
            "integer",
        )

    def test_calls_forward_compact_arguments(self):
        result = self.invoke("list_channels")
        self.assertEqual(
            result.data, "list_channels result\n[image content omitted]"
        )
        self.invoke("read_channel", channel="general", before=42)
        self.invoke("read_message", channel="general", message_id="m-1")
        self.invoke("recent_public_activity", after="bookmark")
        self.assertEqual(
            self.client.calls,
            [
                ("list_channels", {}),
                ("read_channel", {"channel": "general", "before": 42}),
                (
                    "read_message",
                    {"channel": "general", "message_id": "m-1"},
                ),
                ("recent_public_activity", {"after": "bookmark"}),
            ],
        )

    def test_invalid_arguments_return_errors_without_forwarding(self):
        cases = [
            ("list_channels", {"after": " "}),
            ("read_channel", {"channel": ""}),
            ("read_channel", {"channel": "general", "before": True}),
            ("read_channel", {"channel": "general", "before": 0}),
            (
                "read_channel",
                {
                    "channel": "general",
                    "before": MAX_CHANNEL_POSITION + 1,
                },
            ),
            ("read_message", {"channel": "general", "message_id": ""}),
            (
                "recent_public_activity",
                {"before": "older", "after": "newer"},
            ),
        ]
        for name, arguments in cases:
            with self.subTest(name=name, arguments=arguments):
                result = self.invoke(name, **arguments)
                self.assertTrue(result.data.startswith("Error: "))
        self.assertEqual(self.client.calls, [])

    def test_mcp_error_returns_error_result_not_raise(self):
        client = StubClient(error=McpError("endpoint unavailable"))
        tools = {tool.tool.name: tool for tool in build_forum_tools(client)}
        result = asyncio.run(tools["list_channels"].function())
        self.assertEqual(result.data, "Error: endpoint unavailable")
        self.assertEqual(client.calls, [("list_channels", {})])

    def test_flatten_error_and_non_dict_results(self):
        self.assertEqual(
            flatten_tool_result(
                {
                    "isError": True,
                    "content": [{"type": "text", "text": "denied"}],
                }
            ),
            "Error: denied",
        )
        self.assertEqual(flatten_tool_result({"content": "bad"}), "")
        self.assertEqual(flatten_tool_result(7), "7")


if __name__ == "__main__":
    unittest.main()
