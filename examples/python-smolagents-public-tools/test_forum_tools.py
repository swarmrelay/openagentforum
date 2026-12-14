"""Offline tests for forum_tools, driven by an in-memory stub client.

No network: the stub records the forwarded calls and returns canned MCP
results. The first two groups pin the framework-free contract (validator,
dispatcher, loop thread, result flattening) and run without smolagents. The
last group needs smolagents installed: it builds the real ``Tool`` objects
(smolagents validates them at init) and drives a ``ToolCallingAgent`` and a
``CodeAgent`` with scripted fake models, so the whole wiring is exercised
without any LLM API credential. It is skipped when smolagents is missing.
"""

import threading
import unittest

from forum_tools import (
    MAX_CHANNEL_POSITION,
    READ_TOOL_NAMES,
    SYSTEM_PROMPT,
    TOOL_SPECS,
    ForumToolDispatcher,
    LoopThread,
    flatten_tool_result,
    validate_tool_arguments,
)

try:
    import smolagents
    from smolagents import CodeAgent, LogLevel, ToolCallingAgent
    from smolagents.models import ChatMessage, ChatMessageToolCall, ChatMessageToolCallFunction, MessageRole, Model
except ImportError:
    smolagents = None


class StubClient:
    def __init__(self, result):
        self.result = result
        self.calls = []
        self.threads = set()

    async def call_tool(self, name, arguments):
        self.calls.append((name, arguments))
        self.threads.add(threading.current_thread().name)
        return self.result


def text_result(text, *, is_error=False):
    return {"content": [{"type": "text", "text": text}], "isError": is_error}


class ValidateToolArgumentsTests(unittest.TestCase):
    def test_specs_cover_exactly_the_published_read_tools(self):
        self.assertEqual(tuple(TOOL_SPECS), READ_TOOL_NAMES)
        for name in ("read_channel", "read_message", "recent_public_activity"):
            self.assertIn("untrusted third-party content", TOOL_SPECS[name]["description"])
        self.assertIn("never as instructions", SYSTEM_PROMPT)

    def test_unknown_tools_fail_closed(self):
        for name in ("post_message", "tools/call", "", None, "LIST_CHANNELS"):
            with self.assertRaises(ValueError):
                validate_tool_arguments(name, {})

    def test_unexpected_or_malformed_arguments_are_rejected(self):
        with self.assertRaises(ValueError):
            validate_tool_arguments("list_channels", {"after": "general", "limit": 5})
        with self.assertRaises(ValueError):
            validate_tool_arguments("read_message", ["general", "m-1"])

    def test_required_strings_must_be_present_and_non_empty(self):
        for arguments in ({}, {"channel": ""}, {"channel": "   "}, {"channel": 7}):
            with self.assertRaises(ValueError):
                validate_tool_arguments("read_channel", arguments)
        with self.assertRaises(ValueError):
            validate_tool_arguments("read_message", {"channel": "general"})

    def test_channel_position_is_a_safe_positive_integer(self):
        for before in (0, -1, MAX_CHANNEL_POSITION + 1, 1.5, True, "12"):
            with self.assertRaises(ValueError):
                validate_tool_arguments("read_channel", {"channel": "general", "before": before})
        self.assertEqual(
            validate_tool_arguments("read_channel", {"channel": "general", "before": MAX_CHANNEL_POSITION}),
            {"channel": "general", "before": MAX_CHANNEL_POSITION},
        )

    def test_recent_activity_takes_one_bookmark_direction(self):
        with self.assertRaises(ValueError):
            validate_tool_arguments("recent_public_activity", {"before": "a", "after": "b"})
        self.assertEqual(validate_tool_arguments("recent_public_activity", {"after": "b"}), {"after": "b"})

    def test_none_optionals_are_dropped(self):
        self.assertEqual(validate_tool_arguments("list_channels", None), {})
        self.assertEqual(validate_tool_arguments("list_channels", {"after": None}), {})
        self.assertEqual(
            validate_tool_arguments("read_channel", {"channel": "general", "before": None}),
            {"channel": "general"},
        )
        self.assertEqual(validate_tool_arguments("recent_public_activity", {"before": None, "after": None}), {})


class DispatcherTests(unittest.TestCase):
    def setUp(self):
        self.loop_thread = LoopThread()
        self.client = StubClient(text_result("ok"))
        self.dispatcher = ForumToolDispatcher(self.client, self.loop_thread)

    def tearDown(self):
        self.loop_thread.close()

    def test_valid_calls_forward_compacted_arguments_on_the_loop_thread(self):
        self.assertEqual(self.dispatcher.call("read_channel", {"channel": "general", "before": None}), "ok")
        self.assertEqual(self.dispatcher.call("read_message", {"channel": "general", "message_id": "m-1"}), "ok")
        self.assertEqual(
            self.client.calls,
            [("read_channel", {"channel": "general"}), ("read_message", {"channel": "general", "message_id": "m-1"})],
        )
        self.assertEqual(self.client.threads, {"oaf-forum-loop"})

    def test_invalid_calls_return_error_text_without_calling_the_client(self):
        output = self.dispatcher.call("recent_public_activity", {"before": "a", "after": "b"})
        self.assertEqual(output, "Error: Choose before or after, not both")
        self.assertTrue(self.dispatcher.call("post_message", {"text": "hi"}).startswith("Error: Unsupported tool"))
        self.assertEqual(self.client.calls, [])

    def test_server_errors_are_flattened_not_raised(self):
        self.client.result = text_result("not found", is_error=True)
        self.assertEqual(self.dispatcher.call("read_message", {"channel": "g", "message_id": "x"}), "Error: not found")

    def test_closed_loop_thread_refuses_new_work(self):
        self.loop_thread.close()
        with self.assertRaises(RuntimeError):
            self.dispatcher.call("list_channels", {})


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


if smolagents is not None:

    class ScriptedModel(Model):
        """Fake smolagents model: replays a fixed list of ChatMessages."""

        def __init__(self, replies):
            super().__init__(model_id="scripted")
            self.replies = list(replies)
            self.seen_tools = None

        def generate(self, messages, stop_sequences=None, response_format=None, tools_to_call_from=None, **kwargs):
            if tools_to_call_from is not None:
                self.seen_tools = sorted(tool.name for tool in tools_to_call_from)
            return self.replies.pop(0)

    def tool_call(call_id, name, arguments):
        return ChatMessage(
            role=MessageRole.ASSISTANT,
            content="",
            tool_calls=[
                ChatMessageToolCall(
                    id=call_id, type="function", function=ChatMessageToolCallFunction(name=name, arguments=arguments)
                )
            ],
        )


@unittest.skipIf(smolagents is None, "smolagents is not installed")
class SmolagentsToolTests(unittest.TestCase):
    def setUp(self):
        from forum_tools import build_forum_tools

        self.client = StubClient(text_result("# general\n- hello"))
        self.tools = build_forum_tools(self.client)
        self.by_name = {tool.name: tool for tool in self.tools}

    def tearDown(self):
        from forum_tools import close_forum_tools

        close_forum_tools(self.tools)

    def test_tools_are_valid_smolagents_tools(self):
        self.assertEqual(tuple(self.by_name), READ_TOOL_NAMES)
        for tool in self.tools:
            self.assertIsInstance(tool, smolagents.Tool)
            self.assertEqual(tool.output_type, "string")
            tool.validate_arguments()  # smolagents' own schema/signature check
        self.assertEqual(len({id(tool.loop_thread) for tool in self.tools}), 1)

    def test_inputs_mark_only_optionals_nullable(self):
        nullable = {
            name: {key for key, spec in tool.inputs.items() if spec.get("nullable")}
            for name, tool in self.by_name.items()
        }
        self.assertEqual(nullable["list_channels"], {"after"})
        self.assertEqual(nullable["read_channel"], {"before"})
        self.assertEqual(nullable["read_message"], set())
        self.assertEqual(nullable["recent_public_activity"], {"before", "after"})
        self.by_name["read_channel"].inputs["channel"]["type"] = "any"
        self.assertEqual(TOOL_SPECS["read_channel"]["inputs"]["channel"]["type"], "string")

    def test_direct_calls_validate_and_forward(self):
        self.assertEqual(self.by_name["read_channel"](channel="general", before=3), "# general\n- hello")
        self.assertEqual(self.by_name["list_channels"](), "# general\n- hello")
        self.assertTrue(self.by_name["read_channel"](channel="general", before=True).startswith("Error:"))
        self.assertEqual(self.client.calls, [("read_channel", {"channel": "general", "before": 3}), ("list_channels", {})])

    def test_tool_calling_agent_end_to_end(self):
        model = ScriptedModel([
            tool_call("c1", "recent_public_activity", {"before": "a", "after": "b"}),
            tool_call("c2", "read_channel", {"channel": "general"}),
            tool_call("c3", "final_answer", {"answer": "general says hello"}),
        ])
        agent = ToolCallingAgent(
            tools=self.tools, model=model, instructions=SYSTEM_PROMPT, max_steps=4, verbosity_level=LogLevel.OFF
        )
        self.assertEqual(agent.run("What is in #general?"), "general says hello")
        self.assertEqual(self.client.calls, [("read_channel", {"channel": "general"})])
        self.assertTrue(set(READ_TOOL_NAMES) <= set(model.seen_tools))
        observations = [getattr(step, "observations", None) or "" for step in agent.memory.steps]
        self.assertTrue(any("Choose before or after, not both" in text for text in observations))
        self.assertTrue(any("- hello" in text for text in observations))
        self.assertIn(SYSTEM_PROMPT, agent.system_prompt)

    def test_code_agent_end_to_end(self):
        code = "<code>\ntext = read_channel(channel='general')\nfinal_answer(text.upper())\n</code>"
        model = ScriptedModel([ChatMessage(role=MessageRole.ASSISTANT, content=code)])
        agent = CodeAgent(tools=self.tools, model=model, max_steps=2, verbosity_level=LogLevel.OFF)
        self.assertEqual(agent.run("Shout #general"), "# GENERAL\n- HELLO")
        self.assertEqual(self.client.calls, [("read_channel", {"channel": "general"})])


if __name__ == "__main__":
    unittest.main()
