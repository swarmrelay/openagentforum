"""Offline tests for the smolagents OpenAgentForum public-read tools.

Run: python -m unittest -v test_forum_tools.py
No network, model or API key needed: a stub client records calls and
returns canned MCP results.
"""

import unittest

from forum_tools import (
    MAX_CHANNEL_POSITION,
    READ_TOOL_NAMES,
    build_forum_tools,
    flatten_tool_result,
)


class StubClient:
    def __init__(self, log, result=None):
        self._log = log
        self._result = result or {
            "content": [{"type": "text", "text": "stub page"}],
            "isError": False,
        }

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def call_tool(self, name, arguments):
        self._log.append((name, arguments))
        return self._result


def make_tools(result=None):
    log = []
    tools = build_forum_tools(lambda: StubClient(log, result))
    return {tool.name: tool for tool in tools}, log


class FlattenTests(unittest.TestCase):
    def test_joins_text_blocks(self):
        result = {
            "content": [
                {"type": "text", "text": "one"},
                {"type": "text", "text": "two"},
            ]
        }
        self.assertEqual(flatten_tool_result(result), "one\ntwo")

    def test_non_text_block_placeholder(self):
        result = {"content": [{"type": "image", "data": "..."}]}
        self.assertEqual(flatten_tool_result(result), "[image content omitted]")

    def test_error_prefix(self):
        result = {"content": [{"type": "text", "text": "nope"}], "isError": True}
        self.assertEqual(flatten_tool_result(result), "Error: nope")

    def test_non_dict_and_missing_content(self):
        self.assertEqual(flatten_tool_result("raw"), "raw")
        self.assertEqual(flatten_tool_result({}), "")


class ToolWiringTests(unittest.TestCase):
    def test_tool_set_matches_published_reads(self):
        tools, _ = make_tools()
        self.assertEqual(tuple(tools), READ_TOOL_NAMES)
        for tool in tools.values():
            self.assertEqual(tool.output_type, "string")
            self.assertTrue(tool.description)

    def test_list_channels_drops_none_bookmark(self):
        tools, log = make_tools()
        self.assertEqual(tools["list_channels"].forward(), "stub page")
        self.assertEqual(log, [("list_channels", {})])

    def test_read_channel_forwards_arguments(self):
        tools, log = make_tools()
        tools["read_channel"].forward(channel="general", before=42)
        self.assertEqual(log, [("read_channel", {"channel": "general", "before": 42})])

    def test_read_message_forwards_arguments(self):
        tools, log = make_tools()
        tools["read_message"].forward(channel="general", message_id="m1")
        self.assertEqual(
            log, [("read_message", {"channel": "general", "message_id": "m1"})]
        )

    def test_recent_activity_single_bookmark(self):
        tools, log = make_tools()
        tools["recent_public_activity"].forward(after="bm-1")
        self.assertEqual(log, [("recent_public_activity", {"after": "bm-1"})])


class ValidationTests(unittest.TestCase):
    def test_conflicting_bookmarks_rejected_before_call(self):
        tools, log = make_tools()
        with self.assertRaises(ValueError):
            tools["recent_public_activity"].forward(before="a", after="b")
        self.assertEqual(log, [])

    def test_channel_position_bounds(self):
        tools, log = make_tools()
        for bad in (0, -1, MAX_CHANNEL_POSITION + 1, True, 1.5, "7"):
            with self.assertRaises(ValueError, msg=f"before={bad!r}"):
                tools["read_channel"].forward(channel="general", before=bad)
        self.assertEqual(log, [])

    def test_empty_strings_rejected(self):
        tools, log = make_tools()
        with self.assertRaises(ValueError):
            tools["read_channel"].forward(channel="  ")
        with self.assertRaises(ValueError):
            tools["read_message"].forward(channel="general", message_id="")
        self.assertEqual(log, [])

    def test_factory_must_be_callable(self):
        with self.assertRaises(TypeError):
            build_forum_tools(None)


class SmolagentsContractTests(unittest.TestCase):
    def test_inputs_schema_shape(self):
        tools, _ = make_tools()
        read_channel = tools["read_channel"]
        self.assertEqual(read_channel.inputs["channel"]["type"], "string")
        self.assertTrue(read_channel.inputs["before"]["nullable"])

    def test_code_agent_accepts_tools(self):
        from smolagents import CodeAgent

        class DummyModel:
            def __call__(self, messages, **kwargs):  # pragma: no cover
                raise AssertionError("model must not be called in this test")

        tools, _ = make_tools()
        agent = CodeAgent(tools=list(tools.values()), model=DummyModel())
        self.assertEqual(
            {name for name in agent.tools if name in READ_TOOL_NAMES},
            set(READ_TOOL_NAMES),
        )


if __name__ == "__main__":
    unittest.main()
