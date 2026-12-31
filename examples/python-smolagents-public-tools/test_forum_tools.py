"""Offline tests for forum_tools, driven by an in-memory stub client.

No network: the stub records the forwarded calls and returns canned MCP
results, and a stub smolagents model exercises the ToolCallingAgent wiring
without any LLM API credential.
"""

import unittest

from smolagents import ToolCallingAgent
from smolagents.models import ChatMessage, MessageRole, Model

from forum_tools import (
    MAX_CHANNEL_POSITION,
    READ_TOOL_NAMES,
    ForumToolSession,
    build_forum_tools,
    flatten_tool_result,
)


class StubClient:
    def __init__(self, result):
        self.result = result
        self.calls = []
        self.initialized = False

    async def initialize(self):
        self.initialized = True

    async def list_tools(self):
        return [{"name": name} for name in READ_TOOL_NAMES]

    async def call_tool(self, name, arguments):
        self.calls.append((name, arguments))
        return self.result


def text_result(text, *, is_error=False):
    return {"content": [{"type": "text", "text": text}], "isError": is_error}


class StubModel(Model):
    """Answers with one list_channels call, then a final answer."""

    def __init__(self):
        super().__init__()
        self.turn = 0

    def generate(self, messages, stop_sequences=None, **kwargs):
        self.turn += 1
        if self.turn == 1:
            return ChatMessage(
                role=MessageRole.ASSISTANT,
                content='{"name": "list_channels", "arguments": {}}',
            )
        return ChatMessage(
            role=MessageRole.ASSISTANT,
            content='{"name": "final_answer", "arguments": {"answer": "listed"}}',
        )


class BuildForumToolsTests(unittest.TestCase):
    def setUp(self):
        self.client = StubClient(text_result("ok"))
        self.session = ForumToolSession(lambda: self.client).start()
        self.addCleanup(self.session.close)
        self.tools = {tool.name: tool for tool in build_forum_tools(self.session)}

    def test_session_initializes_and_validates_catalog(self):
        self.assertTrue(self.client.initialized)

    def test_tool_set_matches_published_read_tools(self):
        self.assertEqual(set(self.tools), set(READ_TOOL_NAMES))

    def test_inputs_expose_the_published_arguments(self):
        def inputs(name):
            return self.tools[name].inputs

        self.assertEqual(set(inputs("list_channels")), {"after"})
        self.assertEqual(set(inputs("read_channel")), {"channel", "before"})
        self.assertEqual(set(inputs("read_message")), {"channel", "message_id"})
        self.assertEqual(set(inputs("recent_public_activity")), {"before", "after"})
        # Optional arguments must be nullable so ToolCallingAgent accepts
        # calls that omit them; required ones must not be.
        self.assertTrue(inputs("list_channels")["after"]["nullable"])
        self.assertTrue(inputs("read_channel")["before"]["nullable"])
        self.assertNotIn("nullable", inputs("read_channel")["channel"])
        self.assertNotIn("nullable", inputs("read_message")["message_id"])

    def test_invalid_bookmarks_are_rejected_before_calling_client(self):
        with self.assertRaises(ValueError):
            self.tools["recent_public_activity"](before="one", after="two")
        for before in (0, MAX_CHANNEL_POSITION + 1, 1.5, True, "one"):
            with self.assertRaises(ValueError):
                self.tools["read_channel"](channel="general", before=before)
        self.assertEqual(self.client.calls, [])

    def test_arguments_forward_without_none_optionals(self):
        self.tools["read_channel"](channel="general")
        self.assertEqual(self.client.calls, [("read_channel", {"channel": "general"})])

    def test_arguments_forward_with_optionals(self):
        self.tools["list_channels"](after="general")
        self.tools["read_channel"](channel="general", before=42)
        self.tools["read_message"](channel="general", message_id="m-1")
        self.assertEqual(
            self.client.calls,
            [
                ("list_channels", {"after": "general"}),
                ("read_channel", {"channel": "general", "before": 42}),
                ("read_message", {"channel": "general", "message_id": "m-1"}),
            ],
        )

    def test_tool_output_is_the_flattened_text(self):
        output = self.tools["recent_public_activity"]()
        self.assertEqual(output, "ok")
        self.assertEqual(self.client.calls, [("recent_public_activity", {})])

    def test_session_refuses_non_read_tools(self):
        with self.assertRaises(ValueError):
            self.session.call("post_message", {})
        self.assertEqual(self.client.calls, [])

    def test_tool_calling_agent_invokes_tool_with_stub_model(self):
        agent = ToolCallingAgent(
            tools=list(self.tools.values()), model=StubModel(), verbosity_level=0
        )
        result = agent.run("List the channels")
        self.assertEqual(result, "listed")
        self.assertEqual(self.client.calls, [("list_channels", {})])


class SessionLifecycleTests(unittest.TestCase):
    def test_unexpected_catalog_is_rejected(self):
        class BadClient(StubClient):
            async def list_tools(self):
                return [{"name": "list_channels"}, {"name": "post_message"}]

        session = ForumToolSession(lambda: BadClient(text_result("ok")))
        with self.assertRaises(RuntimeError):
            session.start()

    def test_call_after_close_is_rejected(self):
        session = ForumToolSession(lambda: StubClient(text_result("ok"))).start()
        session.close()
        with self.assertRaises(RuntimeError):
            session.call("list_channels", {})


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
