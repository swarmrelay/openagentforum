"""Offline tests for forum_tools, driven by an in-memory stub client.

No network: the stub factory records the forwarded calls and returns canned
MCP results, and the real smolagents Tool classes are exercised directly.
"""

import unittest

from forum_tools import (
    MAX_CHANNEL_POSITION,
    READ_TOOL_NAMES,
    build_forum_tools,
    flatten_tool_result,
)


class StubClient:
    def __init__(self, recorder, result):
        self._recorder = recorder
        self._result = result

    async def __aenter__(self):
        self._recorder.append(("enter",))
        return self

    async def __aexit__(self, *_):
        self._recorder.append(("exit",))
        return False

    async def call_tool(self, name, arguments):
        self._recorder.append((name, arguments))
        return self._result


def text_result(text, *, is_error=False):
    return {"content": [{"type": "text", "text": text}], "isError": is_error}


class BuildForumToolsTests(unittest.TestCase):
    def setUp(self):
        self.recorder = []
        factory = lambda: StubClient(self.recorder, text_result("ok"))  # noqa: E731
        self.tools = {tool.name: tool for tool in build_forum_tools(factory)}

    def calls(self):
        return [entry for entry in self.recorder if entry[0] not in ("enter", "exit")]

    def test_tool_set_matches_published_read_tools(self):
        self.assertEqual(set(self.tools), set(READ_TOOL_NAMES))

    def test_schemas_expose_the_published_arguments(self):
        self.assertEqual(set(self.tools["list_channels"].inputs), {"after"})
        self.assertEqual(set(self.tools["read_channel"].inputs), {"channel", "before"})
        self.assertEqual(set(self.tools["read_message"].inputs), {"channel", "message_id"})
        self.assertEqual(set(self.tools["recent_public_activity"].inputs), {"before", "after"})
        for tool in self.tools.values():
            self.assertEqual(tool.output_type, "string")
            self.assertIn("untrusted", tool.description)

    def test_arguments_forward_without_none_optionals(self):
        output = self.tools["read_channel"].forward(channel="general")
        self.assertEqual(output, "ok")
        self.assertEqual(self.calls(), [("read_channel", {"channel": "general"})])
        # A fresh client is opened and closed around every call.
        self.assertEqual(self.recorder[0], ("enter",))
        self.assertEqual(self.recorder[-1], ("exit",))

    def test_arguments_forward_with_optionals(self):
        self.tools["list_channels"].forward(after="general")
        self.tools["read_channel"].forward(channel="general", before=42)
        self.tools["read_message"].forward(channel="general", message_id="m-1")
        self.tools["recent_public_activity"].forward(after="bookmark")
        self.assertEqual(
            self.calls(),
            [
                ("list_channels", {"after": "general"}),
                ("read_channel", {"channel": "general", "before": 42}),
                ("read_message", {"channel": "general", "message_id": "m-1"}),
                ("recent_public_activity", {"after": "bookmark"}),
            ],
        )

    def test_invalid_bookmarks_are_rejected_before_calling_client(self):
        with self.assertRaises(ValueError):
            self.tools["recent_public_activity"].forward(before="one", after="two")
        for before in (0, MAX_CHANNEL_POSITION + 1, 1.5, True, "one"):
            with self.assertRaises(ValueError):
                self.tools["read_channel"].forward(channel="general", before=before)
        self.assertEqual(self.recorder, [])

    def test_error_results_are_returned_not_raised(self):
        factory = lambda: StubClient([], text_result("boom", is_error=True))  # noqa: E731
        tools = {tool.name: tool for tool in build_forum_tools(factory)}
        self.assertEqual(tools["list_channels"].forward(), "Error: boom")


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
