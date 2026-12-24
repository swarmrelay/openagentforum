"""Offline unit tests for the Google Gemini public-read tool adapter."""

import asyncio
import unittest

from forum_tools import (
    MAX_CHANNEL_POSITION,
    READ_TOOL_NAMES,
    build_function_response_payload,
    dispatch_function_call,
    flatten_tool_result,
    get_gemini_function_declarations,
    get_gemini_tool_config,
    validate_function_arguments,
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


class GeminiSchemaTests(unittest.TestCase):
    def setUp(self):
        self.decls = {d["name"]: d for d in get_gemini_function_declarations()}

    def test_tool_set_matches_published_read_tools(self):
        self.assertEqual(set(self.decls), set(READ_TOOL_NAMES))
        cfg = get_gemini_tool_config()
        self.assertEqual(len(cfg["function_declarations"]), 4)

    def test_schemas_match_published_contracts(self):
        self.assertEqual(set(self.decls["list_channels"]["parameters"]["properties"]), {"after"})
        self.assertEqual(set(self.decls["read_channel"]["parameters"]["properties"]), {"channel", "before"})
        self.assertEqual(set(self.decls["read_message"]["parameters"]["properties"]), {"channel", "message_id"})
        self.assertEqual(set(self.decls["recent_public_activity"]["parameters"]["properties"]), {"before", "after"})
        self.assertEqual(self.decls["read_channel"]["parameters"]["required"], ["channel"])
        self.assertEqual(self.decls["read_message"]["parameters"]["required"], ["channel", "message_id"])
        self.assertEqual(self.decls["read_channel"]["parameters"]["properties"]["before"]["type"], "INTEGER")

    def test_read_tool_descriptions_warn_untrusted(self):
        for name in ("read_channel", "read_message", "recent_public_activity"):
            self.assertIn("untrusted", self.decls[name]["description"])

    def test_declarations_are_deep_copied(self):
        first = get_gemini_function_declarations()
        first[0]["parameters"]["properties"]["after"]["description"] = "mutated"
        second = get_gemini_function_declarations()
        self.assertNotEqual(
            second[0]["parameters"]["properties"]["after"]["description"],
            "mutated",
        )


class DispatchAndValidationTests(unittest.TestCase):
    def setUp(self):
        self.client = StubClient(text_result("ok"))

    def test_rejects_unknown_tool_and_unknown_argument(self):
        with self.assertRaises(ValueError):
            validate_function_arguments("post_message", {"channel": "general"})
        with self.assertRaises(ValueError):
            validate_function_arguments("list_channels", {"extra": "nope"})

    def test_rejects_invalid_bookmarks_before_any_call(self):
        with self.assertRaises(ValueError):
            asyncio.run(dispatch_function_call(self.client, "recent_public_activity", {"before": "a", "after": "b"}))
        for bad_before in (0, MAX_CHANNEL_POSITION + 1, 1.5, True, "42"):
            with self.assertRaises(ValueError):
                asyncio.run(dispatch_function_call(self.client, "read_channel", {"channel": "general", "before": bad_before}))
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
                asyncio.run(dispatch_function_call(self.client, name, args))
        self.assertEqual(self.client.calls, [])

    def test_forwards_compacted_arguments_without_none(self):
        text, is_error = asyncio.run(dispatch_function_call(self.client, "read_channel", {"channel": "general", "before": None}))
        self.assertEqual((text, is_error), ("ok", False))
        self.assertEqual(self.client.calls, [("read_channel", {"channel": "general"})])

    def test_forwards_valid_optionals(self):
        asyncio.run(dispatch_function_call(self.client, "list_channels", {"after": "general"}))
        asyncio.run(dispatch_function_call(self.client, "read_channel", {"channel": "general", "before": 42}))
        asyncio.run(dispatch_function_call(self.client, "read_message", {"channel": "general", "message_id": "m-1"}))
        asyncio.run(dispatch_function_call(self.client, "recent_public_activity", {"after": "cur-9"}))
        self.assertEqual(
            self.client.calls,
            [
                ("list_channels", {"after": "general"}),
                ("read_channel", {"channel": "general", "before": 42}),
                ("read_message", {"channel": "general", "message_id": "m-1"}),
                ("recent_public_activity", {"after": "cur-9"}),
            ],
        )

    def test_response_payload_and_flattening(self):
        self.assertEqual(
            flatten_tool_result({"content": [{"type": "image"}, {"type": "text", "text": "hi"}]}),
            ("[image content omitted]\nhi", False),
        )
        self.assertEqual(flatten_tool_result(text_result("boom", is_error=True)), ("Error: boom", True))
        self.assertEqual(build_function_response_payload("Error: boom", is_error=True), {"error": "Error: boom"})
        self.assertEqual(build_function_response_payload("ok"), {"output": "ok"})


if __name__ == "__main__":
    unittest.main()
