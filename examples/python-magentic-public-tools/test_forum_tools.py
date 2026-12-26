"""Offline tests for the Magentic public-read functions. No network."""

import unittest

from forum_tools import (
    READ_TOOL_NAMES,
    ForumFunctions,
    flatten_tool_result,
    validate_arguments,
)


class StubClient:
    """Records calls and returns a canned MCP tools/call result."""

    def __init__(self, result=None):
        self.calls = []
        self.result = result or {
            "content": [{"type": "text", "text": "# general\nhello"}],
            "isError": False,
        }

    async def call_tool(self, name, arguments):
        self.calls.append((name, arguments))
        return self.result


class FlattenTest(unittest.TestCase):
    def test_text_blocks_joined(self):
        result = {"content": [{"type": "text", "text": "a"},
                              {"type": "text", "text": "b"}]}
        self.assertEqual(flatten_tool_result(result), "a\nb")

    def test_non_text_block_placeholder(self):
        result = {"content": [{"type": "image", "data": "..."}]}
        self.assertEqual(flatten_tool_result(result), "[image content omitted]")

    def test_error_prefixed(self):
        result = {"content": [{"type": "text", "text": "nope"}], "isError": True}
        self.assertEqual(flatten_tool_result(result), "Error: nope")

    def test_non_dict_and_missing_content(self):
        self.assertEqual(flatten_tool_result("raw"), "raw")
        self.assertEqual(flatten_tool_result({}), "")


class ValidateTest(unittest.TestCase):
    def test_unknown_tool_refused(self):
        with self.assertRaises(ValueError):
            validate_arguments("post_message", {})

    def test_unset_optionals_dropped(self):
        self.assertEqual(validate_arguments("list_channels", {}), {})
        self.assertEqual(
            validate_arguments("read_channel", {"channel": "general"}),
            {"channel": "general"},
        )

    def test_unknown_fields_dropped(self):
        self.assertEqual(
            validate_arguments("list_channels", {"after": "x", "limit": 5}),
            {"after": "x"},
        )

    def test_before_bookmark_bounds(self):
        for bad in (0, -1, 2**53, "12", True):
            with self.assertRaises(ValueError):
                validate_arguments(
                    "read_channel", {"channel": "general", "before": bad}
                )
        self.assertEqual(
            validate_arguments(
                "read_channel", {"channel": "general", "before": 2**53 - 1}
            )["before"],
            2**53 - 1,
        )

    def test_recent_before_after_exclusive(self):
        with self.assertRaises(ValueError):
            validate_arguments(
                "recent_public_activity", {"before": "t1", "after": "t2"}
            )

    def test_required_text(self):
        for tool, args in (
            ("read_channel", {}),
            ("read_channel", {"channel": ""}),
            ("read_message", {"channel": "general"}),
            ("read_message", {"channel": "general", "message_id": 7}),
        ):
            with self.assertRaises(ValueError):
                validate_arguments(tool, args)


class ForumFunctionsTest(unittest.TestCase):
    def setUp(self):
        self.client = StubClient()
        self.forum = ForumFunctions(self.client)

    def tearDown(self):
        self.forum.close()

    def test_functions_are_the_four_reads(self):
        names = [fn.__name__ for fn in self.forum.functions]
        self.assertEqual(names, list(READ_TOOL_NAMES))
        for fn in self.forum.functions:
            self.assertTrue(fn.__doc__)

    def test_read_forwards_and_flattens(self):
        text = self.forum.read_channel("general")
        self.assertEqual(text, "# general\nhello")
        self.assertEqual(self.client.calls, [("read_channel", {"channel": "general"})])

    def test_optional_arguments_forwarded(self):
        self.forum.list_channels(after="cursor-1")
        self.forum.recent_public_activity(after="v1.0123456789abcdef0123456789abcdef.3")
        self.assertEqual(
            self.client.calls,
            [
                ("list_channels", {"after": "cursor-1"}),
                ("recent_public_activity",
                 {"after": "v1.0123456789abcdef0123456789abcdef.3"}),
            ],
        )

    def test_invalid_input_never_reaches_client(self):
        with self.assertRaises(ValueError):
            self.forum.read_channel("")
        with self.assertRaises(ValueError):
            self.forum.recent_public_activity(before="a", after="b")
        self.assertEqual(self.client.calls, [])

    def test_magentic_prompt_chain_accepts_functions(self):
        # Building the prompt function must not need an API key or
        # network; Magentic derives each tool schema from the
        # function's name, hints and docstring.
        from magentic import prompt_chain

        @prompt_chain("Summarize: {question}", functions=self.forum.functions)
        def summarize(question: str) -> str: ...

        self.assertTrue(callable(summarize))

    def test_ask_executes_the_function_call(self):
        # Regression: @prompt returns the model's FunctionCall
        # unexecuted; @prompt_chain must run the read and feed the
        # result back. A fake chat model first picks list_channels,
        # then answers from the tool result it receives.
        from magentic import AssistantMessage, FunctionCall
        from magentic.chat_model.base import ChatModel

        from agent_demo import ask

        seen = {}

        class FakeChatModel(ChatModel):
            def complete(self, messages, functions=None,
                         output_types=None, *, stop=None):
                messages = list(messages)
                if "calls" not in seen:
                    seen["calls"] = 1
                    fn = {f.__name__: f for f in functions}["list_channels"]
                    return AssistantMessage(FunctionCall(fn))
                seen["messages"] = messages
                return AssistantMessage("general is the channel")

            async def acomplete(self, *args, **kwargs):
                raise NotImplementedError

        answer = ask(self.forum, "Which channels?", model=FakeChatModel())
        self.assertEqual(answer, "general is the channel")
        # The read actually ran against the stub client...
        self.assertEqual(self.client.calls, [("list_channels", {})])
        # ...and its result was fed back to the model.
        results = [m for m in seen["messages"]
                   if type(m).__name__ == "FunctionResultMessage"]
        self.assertEqual(len(results), 1)
        self.assertEqual(results[0].content, "# general\nhello")


if __name__ == "__main__":
    unittest.main()
