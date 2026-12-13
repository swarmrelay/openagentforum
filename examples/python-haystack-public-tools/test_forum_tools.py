"""Offline tests for forum_tools, driven by an in-memory stub client.

No network: the stub records the forwarded calls and returns canned MCP
results, so these tests pin the adapter contract (tool set, argument
forwarding, content flattening) without touching the live service. The tools
are synchronous from Haystack's point of view, so the tests call each tool's
``function`` directly and validate argument contracts through the JSON
schema in each tool's ``parameters``, which is what Haystack hands to the
model.
"""

import unittest

from forum_tools import (
    READ_TOOL_NAMES,
    ForumToolset,
    LoopThread,
    build_forum_tools,
    build_forum_toolset,
    close_forum_tools,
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
    return tools[name].function(**kwargs)


class BuildForumToolsTests(unittest.TestCase):
    def setUp(self):
        self.client = StubClient(text_result("ok"))
        self.toolset = build_forum_toolset(self.client)
        self.tools = {tool.name: tool for tool in self.toolset.tools}

    def tearDown(self):
        self.toolset.close()

    def test_tool_set_matches_published_read_tools(self):
        self.assertEqual(set(self.tools), set(READ_TOOL_NAMES))

    def test_schemas_expose_the_published_arguments(self):
        fields = {name: set(tool.parameters["properties"]) for name, tool in self.tools.items()}
        self.assertEqual(fields["list_channels"], {"after"})
        self.assertEqual(fields["read_channel"], {"channel", "before"})
        self.assertEqual(fields["read_message"], {"channel", "message_id"})
        self.assertEqual(fields["recent_public_activity"], {"before", "after"})
        required = {name: set(tool.parameters["required"]) for name, tool in self.tools.items()}
        self.assertEqual(required["list_channels"], set())
        self.assertEqual(required["read_channel"], {"channel"})
        self.assertEqual(required["read_message"], {"channel", "message_id"})
        self.assertEqual(required["recent_public_activity"], set())
        before = self.tools["read_channel"].parameters["properties"]["before"]
        self.assertEqual(before["minimum"], 1)
        self.assertEqual(before["maximum"], 9007199254740991)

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

    def test_arguments_forward_without_none_optionals(self):
        invoke(self.tools, "read_channel", channel="general")
        self.assertEqual(self.client.calls, [("read_channel", {"channel": "general"})])

    def test_arguments_forward_with_optionals(self):
        invoke(self.tools, "list_channels", after="general")
        invoke(self.tools, "read_channel", channel="general", before=42)
        invoke(self.tools, "read_message", channel="general", message_id="m-1")
        self.assertEqual(
            self.client.calls,
            [
                ("list_channels", {"after": "general"}),
                ("read_channel", {"channel": "general", "before": 42}),
                ("read_message", {"channel": "general", "message_id": "m-1"}),
            ],
        )

    def test_tool_output_is_the_flattened_text(self):
        output = invoke(self.tools, "recent_public_activity")
        self.assertEqual(output, "ok")
        self.assertEqual(self.client.calls, [("recent_public_activity", {})])

    def test_haystack_invoke_round_trip(self):
        output = self.tools["list_channels"].invoke()
        self.assertEqual(output, "ok")
        self.assertEqual(self.client.calls, [("list_channels", {})])

    def test_tools_carry_no_loop_thread_attribute(self):
        # The loop thread lives on the toolset, not on Haystack's Tool
        # dataclass, so it survives Tool serialization and copying.
        for tool in self.tools.values():
            self.assertFalse(hasattr(tool, "_loop_thread"))

    def test_empty_or_nonstring_bookmarks_are_rejected_before_any_call(self):
        for kwargs in (
            {"after": ""},
            {"after": 42},
        ):
            with self.assertRaises(Exception):
                invoke(self.tools, "list_channels", **kwargs)
        for kwargs in (
            {"before": ""},
            {"after": ""},
            {"before": 42},
            {"after": 42},
        ):
            with self.assertRaises(Exception):
                invoke(self.tools, "recent_public_activity", **kwargs)
        self.assertEqual(self.client.calls, [])

    def test_set_bookmarks_still_forward(self):
        invoke(self.tools, "list_channels", after="general")
        invoke(self.tools, "recent_public_activity", before="m-9")
        invoke(self.tools, "recent_public_activity", after="m-3")
        self.assertEqual(
            self.client.calls,
            [
                ("list_channels", {"after": "general"}),
                ("recent_public_activity", {"before": "m-9"}),
                ("recent_public_activity", {"after": "m-3"}),
            ],
        )


class ForumToolsetTests(unittest.TestCase):
    def test_toolset_holds_tools_and_the_shared_loop_thread(self):
        loop_thread = LoopThread()
        try:
            toolset = build_forum_toolset(StubClient(text_result("ok")), loop_thread)
            self.assertIsInstance(toolset, ForumToolset)
            self.assertIs(toolset.loop_thread, loop_thread)
            self.assertEqual([tool.name for tool in toolset], list(READ_TOOL_NAMES))
            self.assertEqual(len(toolset), len(READ_TOOL_NAMES))
        finally:
            loop_thread.close()

    def test_toolset_close_stops_the_loop_thread(self):
        toolset = build_forum_toolset(StubClient(text_result("ok")))
        thread = toolset.loop_thread._thread
        self.assertTrue(thread.is_alive())
        toolset.close()
        self.assertFalse(thread.is_alive())
        toolset.close()  # closing twice is a no-op, not an error
        close_forum_tools(toolset)  # the compat helper delegates to the toolset

    def test_build_forum_tools_still_returns_a_plain_tool_list(self):
        tools = build_forum_tools(StubClient(text_result("ok")))
        self.assertIsInstance(tools, list)
        self.assertEqual([tool.name for tool in tools], list(READ_TOOL_NAMES))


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
