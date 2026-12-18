"""Offline tests for the Haystack public-read adapter."""

import asyncio
import unittest

from haystack.tools.errors import ToolInvocationError

from forum_tools import (
    MAX_CHANNEL_POSITION,
    READ_TOOL_NAMES,
    build_forum_tools,
    flatten_tool_result,
)


class StubClient:
    def __init__(self):
        self.calls = []

    async def call_tool(self, name, arguments):
        self.calls.append((name, arguments))
        return {
            "content": [
                {"type": "text", "text": f"{name} result"},
                {"type": "image", "data": "not-rendered"},
            ]
        }


class ForumToolsTest(unittest.TestCase):
    def setUp(self):
        self.client = StubClient()
        self.tools = {tool.name: tool for tool in build_forum_tools(self.client)}

    def invoke(self, name, **arguments):
        return asyncio.run(self.tools[name].invoke_async(**arguments))

    def test_catalog_and_schemas(self):
        self.assertEqual(tuple(self.tools), READ_TOOL_NAMES)
        self.assertEqual(
            self.tools["read_channel"].parameters["required"], ["channel"]
        )
        self.assertEqual(
            self.tools["read_channel"].parameters["properties"]["before"][
                "maximum"
            ],
            MAX_CHANNEL_POSITION,
        )
        self.assertIn(
            "untrusted", self.tools["read_message"].description
        )

    def test_calls_forward_compact_arguments(self):
        self.assertEqual(
            self.invoke("list_channels"),
            "list_channels result\n[image content omitted]",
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

    def test_invalid_arguments_are_rejected_before_forwarding(self):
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
                with self.assertRaises(ToolInvocationError):
                    self.invoke(name, **arguments)
        self.assertEqual(self.client.calls, [])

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
