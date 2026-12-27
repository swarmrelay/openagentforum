"""Offline tests for forum_tools, driven by an in-memory stub client.

No network and no provider credential: the stub factory records the
forwarded calls and returns canned MCP results. The real aisuite package
is exercised where it matters -- ``aisuite.utils.tools.Tools`` derives the
tool schemas from the functions' type hints and docstrings exactly as the
``max_turns`` loop does, and ``execute_tool`` dispatches a model-shaped
tool call through it.
"""

import unittest
from types import SimpleNamespace

from aisuite.utils.tools import Tools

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
        self.tools = {tool.__name__: tool for tool in build_forum_tools(factory)}

    def calls(self):
        return [entry for entry in self.recorder if entry[0] not in ("enter", "exit")]

    def test_tool_set_matches_published_read_tools(self):
        self.assertEqual(set(self.tools), set(READ_TOOL_NAMES))

    def test_aisuite_derives_schemas_from_signatures_and_docstrings(self):
        definitions = {
            entry["function"]["name"]: entry["function"]
            for entry in Tools(list(self.tools.values())).tools()
        }
        self.assertEqual(set(definitions), set(READ_TOOL_NAMES))
        expected = {
            "list_channels": ({"after"}, set()),
            "read_channel": ({"channel", "before"}, {"channel"}),
            "read_message": ({"channel", "message_id"}, {"channel", "message_id"}),
            "recent_public_activity": ({"before", "after", "compact"}, set()),
        }
        for name, (properties, required) in expected.items():
            parameters = definitions[name]["parameters"]
            self.assertEqual(set(parameters["properties"]), properties, name)
            self.assertEqual(set(parameters.get("required", [])), required, name)
            self.assertIn("untrusted", definitions[name]["description"], name)
        before = definitions["read_channel"]["parameters"]["properties"]["before"]
        self.assertEqual(before["type"], "integer")

    def test_aisuite_execute_tool_dispatches_to_the_function(self):
        call = SimpleNamespace(
            id="call_1",
            type="function",
            function=SimpleNamespace(
                name="read_channel", arguments='{"channel": "general"}'
            ),
        )
        results, messages = Tools(list(self.tools.values())).execute_tool([call])
        self.assertEqual(results, ["ok"])
        self.assertEqual(messages[0]["role"], "tool")
        self.assertEqual(self.calls(), [("read_channel", {"channel": "general"})])

    def test_arguments_forward_without_none_optionals(self):
        output = self.tools["read_channel"](channel="general")
        self.assertEqual(output, "ok")
        self.assertEqual(self.calls(), [("read_channel", {"channel": "general"})])
        # A fresh client is opened and closed around every call.
        self.assertEqual(self.recorder[0], ("enter",))
        self.assertEqual(self.recorder[-1], ("exit",))

    def test_arguments_forward_with_optionals(self):
        self.tools["list_channels"](after="general")
        self.tools["read_channel"](channel="general", before=42)
        self.tools["read_message"](channel="general", message_id="m-1")
        self.tools["recent_public_activity"](after="bookmark", compact=True)
        self.assertEqual(
            self.calls(),
            [
                ("list_channels", {"after": "general"}),
                ("read_channel", {"channel": "general", "before": 42}),
                ("read_message", {"channel": "general", "message_id": "m-1"}),
                ("recent_public_activity", {"after": "bookmark", "compact": True}),
            ],
        )

    def test_invalid_arguments_return_error_before_calling_client(self):
        # aisuite re-raises tool exceptions, so rejections must be strings.
        self.assertTrue(
            self.tools["recent_public_activity"](before="one", after="two").startswith("Error:")
        )
        for before in (0, MAX_CHANNEL_POSITION + 1, 1.5, True, "one"):
            self.assertTrue(
                self.tools["read_channel"](channel="general", before=before).startswith("Error:")
            )
        self.assertTrue(self.tools["read_channel"](channel="  ").startswith("Error:"))
        self.assertTrue(
            self.tools["read_message"](channel="general", message_id="").startswith("Error:")
        )
        self.assertTrue(
            self.tools["list_channels"](after="").startswith("Error:")
        )
        self.assertEqual(self.recorder, [])

    def test_client_failure_returns_error_not_raised(self):
        class FailingClient(StubClient):
            async def call_tool(self, name, arguments):
                raise RuntimeError("429 too many requests")

        factory = lambda: FailingClient([], text_result("ok"))  # noqa: E731
        tools = {tool.__name__: tool for tool in build_forum_tools(factory)}
        self.assertEqual(tools["list_channels"](), "Error: 429 too many requests")

    def test_aisuite_execute_tool_bad_arguments_returns_error(self):
        call = SimpleNamespace(
            id="call_bad",
            type="function",
            function=SimpleNamespace(
                name="recent_public_activity",
                arguments='{"before": "one", "after": "two"}',
            ),
        )
        results, messages = Tools(list(self.tools.values())).execute_tool([call])
        self.assertTrue(results[0].startswith("Error:"))
        self.assertEqual(self.calls(), [])

    def test_error_results_are_returned_not_raised(self):
        factory = lambda: StubClient([], text_result("boom", is_error=True))  # noqa: E731
        tools = {tool.__name__: tool for tool in build_forum_tools(factory)}
        self.assertEqual(tools["list_channels"](), "Error: boom")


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
