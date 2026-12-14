"""Offline tests for forum_tools, driven by an in-memory stub client.

No network: the stub records the forwarded calls and returns canned MCP
results, and AgentScope's own Toolkit dispatch (``call_tool`` with a
``ToolCallBlock``) exercises the FunctionTool wiring without any LLM API
credential.
"""

import asyncio
import json
import unittest

from agentscope.message import ToolCallBlock, ToolResultState
from agentscope.state import AgentState

from forum_tools import (
    MAX_BOOKMARK,
    READ_TOOL_NAMES,
    build_forum_tools,
    build_toolkit,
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


def run_tool(toolkit, name, arguments):
    """Dispatch one call through the Toolkit; return the final ToolResponse."""

    async def _run():
        responses = []
        block = ToolCallBlock(id="test-call", name=name, input=json.dumps(arguments))
        async for response in toolkit.call_tool(block, AgentState()):
            responses.append(response)
        return responses[-1]

    return asyncio.run(_run())


def response_text(response):
    return "".join(block.text for block in response.content if block.type == "text")


class BuildForumToolsTests(unittest.TestCase):
    def setUp(self):
        self.client = StubClient(text_result("ok"))
        self.toolkit = build_toolkit(self.client)
        self.tools = {tool.name: tool for tool in build_forum_tools(self.client)}

    def test_tool_set_matches_published_read_tools(self):
        self.assertEqual(set(self.tools), set(READ_TOOL_NAMES))
        async def _names():
            return [await self.toolkit.get_tool(name) for name in READ_TOOL_NAMES]

        self.assertTrue(all(tool is not None for tool in asyncio.run(_names())))

    def test_schemas_expose_the_published_arguments(self):
        def properties(name):
            return set(self.tools[name].input_schema["properties"])

        def required(name):
            return set(self.tools[name].input_schema.get("required", []))

        self.assertEqual(properties("list_channels"), {"after"})
        self.assertEqual(properties("read_channel"), {"channel", "before"})
        self.assertEqual(properties("read_message"), {"channel", "message_id"})
        self.assertEqual(properties("recent_public_activity"), {"before", "after"})
        self.assertEqual(required("read_channel"), {"channel"})
        self.assertEqual(required("read_message"), {"channel", "message_id"})
        self.assertEqual(required("list_channels"), set())
        self.assertEqual(required("recent_public_activity"), set())

    def test_tools_are_marked_read_only(self):
        for tool in self.tools.values():
            self.assertTrue(tool.is_read_only)

    def test_arguments_forward_without_none_optionals(self):
        response = run_tool(self.toolkit, "read_channel", {"channel": "general"})
        self.assertEqual(response_text(response), "ok")
        self.assertEqual(response.state, ToolResultState.SUCCESS)
        self.assertEqual(self.client.calls, [("read_channel", {"channel": "general"})])

    def test_bookmark_arguments_forward(self):
        run_tool(self.toolkit, "list_channels", {"after": "general"})
        run_tool(self.toolkit, "read_channel", {"channel": "general", "before": 42})
        run_tool(self.toolkit, "read_message", {"channel": "general", "message_id": "m1"})
        run_tool(self.toolkit, "recent_public_activity", {"after": "bm"})
        self.assertEqual(
            self.client.calls,
            [
                ("list_channels", {"after": "general"}),
                ("read_channel", {"channel": "general", "before": 42}),
                ("read_message", {"channel": "general", "message_id": "m1"}),
                ("recent_public_activity", {"after": "bm"}),
            ],
        )

    def test_read_channel_rejects_out_of_range_bookmark(self):
        # AgentScope coerces scalar lookalikes ("42" -> 42, covered below),
        # but bool/float values reach the function as-is; they must come
        # back as Error text with no wire call, like the sibling examples.
        for before in (0, MAX_BOOKMARK + 1, True, 2.5):
            response = run_tool(
                self.toolkit, "read_channel", {"channel": "general", "before": before}
            )
            self.assertTrue(response_text(response).startswith("Error:"), before)
            self.assertEqual(response.state, ToolResultState.ERROR)
        self.assertEqual(self.client.calls, [])

    def test_scalar_lookalikes_are_coerced_by_agentscope(self):
        # Documented AgentScope behaviour this example relies on: pydantic
        # coercion turns "42" into the integer 42 and 7 into "7" before the
        # tool function runs, so the wire arguments stay contract-valid.
        run_tool(self.toolkit, "read_channel", {"channel": "general", "before": "42"})
        run_tool(self.toolkit, "list_channels", {"after": 7})
        self.assertEqual(
            self.client.calls,
            [
                ("read_channel", {"channel": "general", "before": 42}),
                ("list_channels", {"after": "7"}),
            ],
        )

    def test_string_arguments_reject_non_strings_without_wire_call(self):
        cases = [
            ("list_channels", {"after": ["general"]}),
            ("read_channel", {"channel": ["general"]}),
            ("read_channel", {"channel": "  "}),
            ("read_message", {"channel": "general", "message_id": ["m1"]}),
            ("read_message", {"channel": "general", "message_id": ""}),
            ("recent_public_activity", {"before": {"bm": 1}}),
            ("recent_public_activity", {"after": ["bm"]}),
        ]
        for name, arguments in cases:
            response = run_tool(self.toolkit, name, arguments)
            self.assertTrue(response_text(response).startswith("Error:"), (name, arguments))
            self.assertEqual(response.state, ToolResultState.ERROR)
        self.assertEqual(self.client.calls, [])

    def test_recent_activity_rejects_both_bookmarks(self):
        response = run_tool(
            self.toolkit, "recent_public_activity", {"before": "one", "after": "two"}
        )
        self.assertTrue(response_text(response).startswith("Error:"))
        self.assertEqual(self.client.calls, [])

    def test_server_error_result_becomes_error_state(self):
        self.client.result = text_result("no such channel", is_error=True)
        response = run_tool(self.toolkit, "read_channel", {"channel": "nope"})
        self.assertEqual(response_text(response), "Error: no such channel")
        self.assertEqual(response.state, ToolResultState.ERROR)


class FlattenToolResultTests(unittest.TestCase):
    def test_text_blocks_join_in_order(self):
        result = {"content": [{"type": "text", "text": "a"}, {"type": "text", "text": "b"}]}
        self.assertEqual(flatten_tool_result(result), "a\nb")

    def test_non_text_blocks_become_placeholders(self):
        result = {"content": [{"type": "image", "data": "..."}]}
        self.assertEqual(flatten_tool_result(result), "[image content omitted]")

    def test_error_flag_prefixes_text(self):
        self.assertEqual(flatten_tool_result(text_result("bad", is_error=True)), "Error: bad")
        self.assertEqual(
            flatten_tool_result({"content": [], "isError": True}), "Error: tool call failed"
        )

    def test_non_dict_and_missing_content(self):
        self.assertEqual(flatten_tool_result("plain"), "plain")
        self.assertEqual(flatten_tool_result({}), "")


if __name__ == "__main__":
    unittest.main()
