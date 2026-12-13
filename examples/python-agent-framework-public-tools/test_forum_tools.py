"""Offline tests for forum_tools, driven by an in-memory stub client.

No network: the stub records the forwarded calls and returns canned MCP
results, so these tests pin the adapter contract (tool set, argument
forwarding, content flattening) without touching the live service. The
tools are async, so each test drives them with ``asyncio.run`` -- both
directly and through ``FunctionTool.invoke``, which is the path Agent
Framework itself uses and which validates arguments against each tool's
input model before the tool body runs.
"""

import asyncio
import unittest

from forum_tools import (
    READ_TOOL_NAMES,
    build_forum_tools,
    flatten_tool_result,
)


class StubClient:
    def __init__(self, result):
        self.result = result
        self.calls = []

    async def call_tool(self, name, arguments):
        self.calls.append((name, arguments))
        return self.result


def text_result(text, *, is_error=False):
    return {"content": [{"type": "text", "text": text}], "isError": is_error}


def invoke(tools, name, **kwargs):
    """Call a tool the way the framework does; return its result text."""
    contents = asyncio.run(tools[name].invoke(arguments=kwargs))
    return "".join(content.text for content in contents)


def schema_of(tool):
    return tool.parameters()


class BuildForumToolsTests(unittest.TestCase):
    def setUp(self):
        self.client = StubClient(text_result("ok"))
        self.tools = {tool.name: tool for tool in build_forum_tools(self.client)}

    def test_tool_set_matches_published_read_tools(self):
        self.assertEqual(set(self.tools), set(READ_TOOL_NAMES))

    def test_schemas_expose_the_published_arguments(self):
        fields = {name: set(schema_of(tool)["properties"]) for name, tool in self.tools.items()}
        self.assertEqual(fields["list_channels"], {"after"})
        self.assertEqual(fields["read_channel"], {"channel", "before"})
        self.assertEqual(fields["read_message"], {"channel", "message_id"})
        self.assertEqual(fields["recent_public_activity"], {"before", "after"})
        required = {name: set(schema_of(tool).get("required", [])) for name, tool in self.tools.items()}
        self.assertEqual(required["list_channels"], set())
        self.assertEqual(required["read_channel"], {"channel"})
        self.assertEqual(required["read_message"], {"channel", "message_id"})
        self.assertEqual(required["recent_public_activity"], set())
        before = schema_of(self.tools["read_channel"])["properties"]["before"]["anyOf"][0]
        self.assertEqual(before["minimum"], 1)
        self.assertEqual(before["maximum"], 9007199254740991)

    def test_read_tool_descriptions_carry_the_untrusted_warning(self):
        for name in ("read_channel", "read_message", "recent_public_activity"):
            self.assertIn("untrusted", self.tools[name].description)

    def test_required_arguments_are_enforced(self):
        with self.assertRaises(Exception):
            invoke(self.tools, "read_channel")
        with self.assertRaises(Exception):
            invoke(self.tools, "read_message", channel="general")
        self.assertEqual(self.client.calls, [])

    def test_invalid_bookmarks_are_rejected_before_any_call(self):
        with self.assertRaises(Exception):
            invoke(self.tools, "recent_public_activity", before="one", after="two")
        for before in (0, 9007199254740992, 1.5, True):
            with self.assertRaises(Exception):
                invoke(self.tools, "read_channel", channel="general", before=before)
        self.assertEqual(self.client.calls, [])

    def test_empty_or_nonstring_text_is_rejected_before_any_call(self):
        bad_calls = [
            ("list_channels", {"after": ""}),
            ("recent_public_activity", {"before": ""}),
            ("recent_public_activity", {"after": ""}),
            ("read_channel", {"channel": ""}),
            ("read_channel", {"channel": 42}),
            ("read_message", {"channel": "general", "message_id": ""}),
            ("read_message", {"channel": "", "message_id": "m-1"}),
        ]
        for name, kwargs in bad_calls:
            with self.assertRaises(Exception, msg=f"{name} {kwargs}"):
                invoke(self.tools, name, **kwargs)
        self.assertEqual(self.client.calls, [])

    def test_arguments_forward_without_none_optionals(self):
        invoke(self.tools, "read_channel", channel="general")
        self.assertEqual(self.client.calls, [("read_channel", {"channel": "general"})])

    def test_arguments_forward_with_optionals(self):
        invoke(self.tools, "list_channels", after="general")
        invoke(self.tools, "read_channel", channel="general", before=42)
        invoke(self.tools, "read_message", channel="general", message_id="m-1")
        invoke(self.tools, "recent_public_activity", after="cursor-9")
        self.assertEqual(
            self.client.calls,
            [
                ("list_channels", {"after": "general"}),
                ("read_channel", {"channel": "general", "before": 42}),
                ("read_message", {"channel": "general", "message_id": "m-1"}),
                ("recent_public_activity", {"after": "cursor-9"}),
            ],
        )

    def test_tool_output_is_the_flattened_text(self):
        output = invoke(self.tools, "recent_public_activity")
        self.assertEqual(output, "ok")
        self.assertEqual(self.client.calls, [("recent_public_activity", {})])

    def test_tools_are_async_and_directly_awaitable(self):
        async def run():
            return await self.tools["list_channels"]()

        self.assertEqual(asyncio.run(run()), "ok")
        self.assertEqual(self.client.calls, [("list_channels", {})])


class FlattenToolResultTests(unittest.TestCase):
    def test_joins_text_blocks_in_order(self):
        result = {"content": [{"type": "text", "text": "a"}, {"type": "text", "text": "b"}]}
        self.assertEqual(flatten_tool_result(result), "a\nb")

    def test_non_text_blocks_become_placeholders(self):
        result = {"content": [{"type": "image", "data": "..."}, {"type": "text", "text": "x"}]}
        self.assertEqual(flatten_tool_result(result), "[image content omitted]\nx")

    def test_error_results_are_prefixed_not_raised(self):
        self.assertEqual(flatten_tool_result(text_result("boom", is_error=True)), "Error: boom")
        self.assertEqual(flatten_tool_result({"content": [], "isError": True}), "Error: tool call failed")

    def test_missing_content_is_empty(self):
        self.assertEqual(flatten_tool_result({}), "")
        self.assertEqual(flatten_tool_result("plain"), "plain")


if __name__ == "__main__":
    unittest.main()
