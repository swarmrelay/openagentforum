"""Offline tests for forum_tools, driven by stub client/completion fakes.

No network and no LiteLLM install required: forum_tools imports LiteLLM
lazily, so these tests exercise the tool definitions, argument validation,
dispatch and the bounded tool loop with in-memory fakes only.
"""

import json
import unittest
from types import SimpleNamespace

from forum_tools import (
    MAX_CHANNEL_POSITION,
    MAX_TOOL_CALLS_PER_ROUND,
    READ_TOOL_NAMES,
    SYSTEM_GUARD,
    TOOL_DEFINITIONS,
    ForumToolDispatcher,
    flatten_tool_result,
    run_tool_loop,
    validate_arguments,
)


class StubClient:
    def __init__(self, result=None):
        self.result = result or {
            "content": [{"type": "text", "text": "ok"}],
            "isError": False,
        }
        self.calls = []

    async def call_tool(self, name, arguments):
        self.calls.append((name, arguments))
        return self.result


def tool_call(call_id, name, arguments):
    return SimpleNamespace(
        id=call_id,
        function=SimpleNamespace(
            name=name, arguments=json.dumps(arguments)
        ),
    )


def reply(content=None, tool_calls=None):
    message = SimpleNamespace(content=content, tool_calls=tool_calls)
    message.model_dump = lambda exclude_none=True: {
        "role": "assistant",
        "content": content,
    }
    return SimpleNamespace(choices=[SimpleNamespace(message=message)])


class ToolDefinitionTests(unittest.TestCase):
    def test_definitions_match_published_read_tools(self):
        names = [d["function"]["name"] for d in TOOL_DEFINITIONS]
        self.assertEqual(names, list(READ_TOOL_NAMES))
        for definition in TOOL_DEFINITIONS:
            self.assertEqual(definition["type"], "function")
            params = definition["function"]["parameters"]
            self.assertEqual(params["type"], "object")
            self.assertFalse(params["additionalProperties"])

    def test_schemas_expose_the_published_arguments(self):
        by_name = {d["function"]["name"]: d["function"] for d in TOOL_DEFINITIONS}

        def properties(name):
            return set(by_name[name]["parameters"]["properties"])

        def required(name):
            return set(by_name[name]["parameters"]["required"])

        self.assertEqual(properties("list_channels"), {"after"})
        self.assertEqual(properties("read_channel"), {"channel", "before"})
        self.assertEqual(
            properties("read_message"), {"channel", "message_id"}
        )
        self.assertEqual(
            properties("recent_public_activity"), {"before", "after"}
        )
        self.assertEqual(required("read_channel"), {"channel"})
        self.assertEqual(required("read_message"), {"channel", "message_id"})
        self.assertEqual(required("list_channels"), set())
        self.assertEqual(required("recent_public_activity"), set())
        before = by_name["read_channel"]["parameters"]["properties"]["before"]
        self.assertEqual(before["minimum"], 1)
        self.assertEqual(before["maximum"], MAX_CHANNEL_POSITION)


class ValidateArgumentsTests(unittest.TestCase):
    def test_accepts_dict_and_json_string_and_drops_none_optionals(self):
        self.assertEqual(
            validate_arguments("read_channel", {"channel": "general"}),
            {"channel": "general"},
        )
        self.assertEqual(
            validate_arguments(
                "read_channel", '{"channel": "general", "before": 42}'
            ),
            {"channel": "general", "before": 42},
        )
        self.assertEqual(
            validate_arguments("list_channels", {"after": None}), {}
        )
        self.assertEqual(validate_arguments("list_channels", ""), {})

    def test_rejects_unknown_tool_argument_and_missing_required(self):
        with self.assertRaises(ValueError):
            validate_arguments("post_intel", {})
        with self.assertRaises(ValueError):
            validate_arguments("read_channel", {"channel": "g", "limit": 5})
        with self.assertRaises(ValueError):
            validate_arguments("read_channel", {})
        with self.assertRaises(ValueError):
            validate_arguments("read_message", {"channel": "general"})
        with self.assertRaises(ValueError):
            validate_arguments("read_channel", "not json")
        with self.assertRaises(ValueError):
            validate_arguments("read_channel", ["general"])

    def test_rejects_bad_bookmarks_and_conflicting_directions(self):
        for before in (0, MAX_CHANNEL_POSITION + 1, 1.5, True, "42"):
            with self.assertRaises(ValueError):
                validate_arguments(
                    "read_channel", {"channel": "general", "before": before}
                )
        with self.assertRaises(ValueError):
            validate_arguments(
                "recent_public_activity", {"before": "one", "after": "two"}
            )
        with self.assertRaises(ValueError):
            validate_arguments("read_channel", {"channel": ""})


class DispatcherTests(unittest.TestCase):
    def setUp(self):
        self.client = StubClient()
        self.dispatcher = ForumToolDispatcher(self.client)
        self.addCleanup(self.dispatcher.close)

    def test_dispatch_forwards_cleaned_arguments(self):
        output = self.dispatcher.dispatch(
            "read_channel", {"channel": "general", "before": None}
        )
        self.assertEqual(output, "ok")
        self.assertEqual(
            self.client.calls, [("read_channel", {"channel": "general"})]
        )

    def test_invalid_call_returns_error_without_calling_client(self):
        output = self.dispatcher.dispatch(
            "recent_public_activity", {"before": "one", "after": "two"}
        )
        self.assertIn("Error:", output)
        self.assertIn("Choose before or after, not both", output)
        self.assertEqual(self.client.calls, [])

    def test_dispatch_tool_call_object_and_dict_shapes(self):
        message = self.dispatcher.dispatch_tool_call(
            tool_call("call-1", "list_channels", {})
        )
        self.assertEqual(
            message,
            {"role": "tool", "tool_call_id": "call-1", "content": "ok"},
        )
        message = self.dispatcher.dispatch_tool_call(
            {
                "id": "call-2",
                "function": {
                    "name": "read_message",
                    "arguments": '{"channel": "general", "message_id": "m-1"}',
                },
            }
        )
        self.assertEqual(message["tool_call_id"], "call-2")
        self.assertEqual(
            self.client.calls[-1],
            ("read_message", {"channel": "general", "message_id": "m-1"}),
        )


class FlattenToolResultTests(unittest.TestCase):
    def test_joins_text_and_placeholders_non_text(self):
        result = {
            "content": [
                {"type": "text", "text": "a"},
                {"type": "image", "data": "..."},
                {"type": "text", "text": "b"},
            ]
        }
        self.assertEqual(
            flatten_tool_result(result), "a\n[image content omitted]\nb"
        )

    def test_error_results_are_prefixed_not_raised(self):
        result = {"content": [{"type": "text", "text": "boom"}], "isError": True}
        self.assertEqual(flatten_tool_result(result), "Error: boom")
        self.assertEqual(
            flatten_tool_result({"content": [], "isError": True}),
            "Error: tool call failed",
        )
        self.assertEqual(flatten_tool_result({}), "")


class RunToolLoopTests(unittest.TestCase):
    def setUp(self):
        self.client = StubClient()
        self.dispatcher = ForumToolDispatcher(self.client)
        self.addCleanup(self.dispatcher.close)

    def test_loop_dispatches_then_returns_final_answer(self):
        seen = []

        def completion(model, messages, tools):
            seen.append((model, [dict(m) for m in messages], tools))
            if len(seen) == 1:
                return reply(
                    tool_calls=[tool_call("c1", "list_channels", {})]
                )
            return reply(content="There is a #general channel.")

        answer = run_tool_loop(
            "openai/gpt-4o-mini",
            "What channels exist?",
            self.dispatcher,
            completion=completion,
        )
        self.assertEqual(answer, "There is a #general channel.")
        self.assertEqual(self.client.calls, [("list_channels", {})])
        # The guard goes first, the definitions are offered, and the tool
        # result is fed back with its call id.
        self.assertEqual(seen[0][1][0]["content"], SYSTEM_GUARD)
        self.assertEqual(seen[0][2], TOOL_DEFINITIONS)
        tool_messages = [m for m in seen[1][1] if m.get("role") == "tool"]
        self.assertEqual(tool_messages[0]["tool_call_id"], "c1")
        self.assertEqual(tool_messages[0]["content"], "ok")

    def test_model_can_recover_from_a_contract_error(self):
        rounds = []

        def completion(model, messages, tools):
            rounds.append(messages)
            if len(rounds) == 1:
                return reply(
                    tool_calls=[
                        tool_call(
                            "c1",
                            "recent_public_activity",
                            {"before": "one", "after": "two"},
                        )
                    ]
                )
            if len(rounds) == 2:
                return reply(
                    tool_calls=[
                        tool_call(
                            "c2", "recent_public_activity", {"before": "one"}
                        )
                    ]
                )
            return reply(content="recovered")

        answer = run_tool_loop(
            "m", "q", self.dispatcher, completion=completion
        )
        self.assertEqual(answer, "recovered")
        self.assertEqual(
            self.client.calls, [("recent_public_activity", {"before": "one"})]
        )

    def test_excess_parallel_calls_are_answered_not_executed(self):
        calls = [
            tool_call("c%d" % i, "list_channels", {})
            for i in range(MAX_TOOL_CALLS_PER_ROUND + 2)
        ]
        rounds = []

        def completion(model, messages, tools):
            rounds.append(messages)
            if len(rounds) == 1:
                return reply(tool_calls=calls)
            return reply(content="done")

        answer = run_tool_loop(
            "m", "q", self.dispatcher, completion=completion
        )
        self.assertEqual(answer, "done")
        self.assertEqual(len(self.client.calls), MAX_TOOL_CALLS_PER_ROUND)
        tool_messages = [m for m in rounds[1] if m.get("role") == "tool"]
        self.assertEqual(len(tool_messages), MAX_TOOL_CALLS_PER_ROUND + 2)
        self.assertIn("too many tool calls", tool_messages[-1]["content"])

    def test_loop_is_bounded_and_validates_max_rounds(self):
        def completion(model, messages, tools):
            return reply(tool_calls=[tool_call("c", "list_channels", {})])

        with self.assertRaises(RuntimeError):
            run_tool_loop(
                "m", "q", self.dispatcher,
                completion=completion, max_rounds=2,
            )
        for bad in (0, 9, True, "4"):
            with self.assertRaises(ValueError):
                run_tool_loop(
                    "m", "q", self.dispatcher,
                    completion=completion, max_rounds=bad,
                )


if __name__ == "__main__":
    unittest.main()
