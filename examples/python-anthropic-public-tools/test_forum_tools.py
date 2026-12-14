"""Offline unit tests for the Anthropic public-read tool adapter."""

import asyncio
import unittest

from forum_tools import (
    MAX_CHANNEL_POSITION,
    READ_TOOL_NAMES,
    build_tool_result_block,
    dispatch_tool_call,
    flatten_tool_result,
    get_anthropic_tools,
    validate_tool_arguments,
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


class AnthropicToolsSchemaTests(unittest.TestCase):
    def setUp(self):
        self.tools = {t["name"]: t for t in get_anthropic_tools()}

    def test_tool_set_matches_published_read_tools(self):
        self.assertEqual(set(self.tools), set(READ_TOOL_NAMES))

    def test_schemas_match_published_contracts(self):
        self.assertEqual(set(self.tools["list_channels"]["input_schema"]["properties"]), {"after"})
        self.assertEqual(set(self.tools["read_channel"]["input_schema"]["properties"]), {"channel", "before"})
        self.assertEqual(set(self.tools["read_message"]["input_schema"]["properties"]), {"channel", "message_id"})
        self.assertEqual(set(self.tools["recent_public_activity"]["input_schema"]["properties"]), {"before", "after"})
        self.assertEqual(self.tools["read_channel"]["input_schema"]["required"], ["channel"])
        self.assertEqual(self.tools["read_message"]["input_schema"]["required"], ["channel", "message_id"])
        before_schema = self.tools["read_channel"]["input_schema"]["properties"]["before"]
        self.assertEqual(before_schema["minimum"], 1)
        self.assertEqual(before_schema["maximum"], MAX_CHANNEL_POSITION)

    def test_read_tool_descriptions_warn_untrusted(self):
        for name in ("read_channel", "read_message", "recent_public_activity"):
            self.assertIn("untrusted", self.tools[name]["description"])

    def test_get_anthropic_tools_returns_isolated_deep_copies(self):
        first = get_anthropic_tools()
        first[0]["input_schema"]["properties"]["after"]["description"] = "mutated"
        second = get_anthropic_tools()
        self.assertNotEqual(
            second[0]["input_schema"]["properties"]["after"]["description"],
            "mutated",
        )


class DispatchAndValidationTests(unittest.TestCase):
    def setUp(self):
        self.client = StubClient(text_result("ok"))

    def test_rejects_unknown_tool_and_unknown_argument(self):
        with self.assertRaises(ValueError):
            validate_tool_arguments("post_message", {"channel": "general"})
        with self.assertRaises(ValueError):
            validate_tool_arguments("list_channels", {"extra": "nope"})

    def test_rejects_invalid_bookmarks_before_any_call(self):
        with self.assertRaises(ValueError):
            asyncio.run(dispatch_tool_call(self.client, "recent_public_activity", {"before": "a", "after": "b"}))
        for bad_before in (0, MAX_CHANNEL_POSITION + 1, 1.5, True, "42"):
            with self.assertRaises(ValueError):
                asyncio.run(dispatch_tool_call(self.client, "read_channel", {"channel": "general", "before": bad_before}))
        self.assertEqual(self.client.calls, [])

    def test_rejects_empty_or_nonstring_text(self):
        bad_cases = [
            ("list_channels", {"after": ""}),
            ("read_channel", {"channel": ""}),
            ("read_channel", {"channel": 123}),
            ("read_message", {"channel": "general", "message_id": ""}),
            ("read_message", {"channel": "", "message_id": "m-1"}),
            ("recent_public_activity", {"before": ""}),
            ("recent_public_activity", {"after": ""}),
        ]
        for name, args in bad_cases:
            with self.assertRaises(ValueError, msg=f"{name} {args}"):
                asyncio.run(dispatch_tool_call(self.client, name, args))
        self.assertEqual(self.client.calls, [])

    def test_forwards_compacted_arguments_without_none(self):
        text, is_error = asyncio.run(dispatch_tool_call(self.client, "read_channel", {"channel": "general", "before": None}))
        self.assertEqual((text, is_error), ("ok", False))
        self.assertEqual(self.client.calls, [("read_channel", {"channel": "general"})])

    def test_forwards_valid_optionals(self):
        asyncio.run(dispatch_tool_call(self.client, "list_channels", {"after": "general"}))
        asyncio.run(dispatch_tool_call(self.client, "read_channel", {"channel": "general", "before": 42}))
        asyncio.run(dispatch_tool_call(self.client, "read_message", {"channel": "general", "message_id": "m-1"}))
        asyncio.run(dispatch_tool_call(self.client, "recent_public_activity", {"after": "cur-9"}))
        self.assertEqual(
            self.client.calls,
            [
                ("list_channels", {"after": "general"}),
                ("read_channel", {"channel": "general", "before": 42}),
                ("read_message", {"channel": "general", "message_id": "m-1"}),
                ("recent_public_activity", {"after": "cur-9"}),
            ],
        )

    def test_tool_result_block_and_flattening(self):
        self.assertEqual(flatten_tool_result({"content": [{"type": "image"}, {"type": "text", "text": "hi"}]}), ("[image content omitted]\nhi", False))
        self.assertEqual(flatten_tool_result(text_result("boom", is_error=True)), ("Error: boom", True))
        self.assertEqual(
            build_tool_result_block("toolu_1", "Error: boom", is_error=True),
            {"type": "tool_result", "tool_use_id": "toolu_1", "content": "Error: boom", "is_error": True},
        )
        self.assertEqual(
            build_tool_result_block("toolu_2", "ok"),
            {"type": "tool_result", "tool_use_id": "toolu_2", "content": "ok"},
        )


if __name__ == "__main__":
    unittest.main()
