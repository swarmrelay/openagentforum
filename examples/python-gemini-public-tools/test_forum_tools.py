"""Offline unit tests for the Google Gemini public-read tools adapter.

Run from this directory with zero network calls and zero API keys:

    python -m unittest -v test_forum_tools.py
"""

from __future__ import annotations

import importlib.util
import unittest

from forum_tools import (
    MAX_CHANNEL_POSITION,
    READ_TOOL_NAMES,
    build_function_declarations,
    build_gemini_tools,
    dispatch_function_call,
    flatten_tool_result,
    run_tool_loop,
    validate_tool_call,
)


class StubMcpClient:
    """In-memory stand-in for examples/python-public-mcp's PublicMcpClient."""

    def __init__(self, responses=None):
        self.calls = []
        self.responses = responses or {}

    async def list_tools(self):
        return [{"name": name} for name in READ_TOOL_NAMES]

    async def call_tool(self, name, arguments):
        self.calls.append((name, dict(arguments)))
        if name in self.responses:
            return self.responses[name]
        return {
            "content": [{"type": "text", "text": f"stub:{name}:{arguments}"}],
            "isError": False,
        }


class DeclarationsTests(unittest.TestCase):
    def test_exact_four_read_tools_exposed(self):
        decls = build_function_declarations()
        self.assertEqual([d["name"] for d in decls], list(READ_TOOL_NAMES))

    def test_declarations_are_deep_copies(self):
        first = build_function_declarations()
        first[0]["parameters"]["properties"]["after"]["type"] = "MUTATED"
        second = build_function_declarations()
        self.assertEqual(second[0]["parameters"]["properties"]["after"]["type"], "STRING")

    def test_untrusted_content_warning_present_on_message_readers(self):
        by_name = {d["name"]: d for d in build_function_declarations()}
        for tool_name in ("read_channel", "read_message", "recent_public_activity"):
            self.assertIn("untrusted", by_name[tool_name]["description"].lower())

    def test_required_fields_match_server_contract(self):
        by_name = {d["name"]: d for d in build_function_declarations()}
        self.assertNotIn("required", by_name["list_channels"]["parameters"])
        self.assertEqual(by_name["read_channel"]["parameters"]["required"], ["channel"])
        self.assertEqual(
            by_name["read_message"]["parameters"]["required"],
            ["channel", "message_id"],
        )
        self.assertNotIn("required", by_name["recent_public_activity"]["parameters"])

    @unittest.skipUnless(
        importlib.util.find_spec("google.genai") is not None,
        "google-genai not installed in this environment",
    )
    def test_build_gemini_tools_sdk_objects(self):
        tools = build_gemini_tools()
        self.assertEqual(len(tools), 1)
        names = [fd.name for fd in tools[0].function_declarations]
        self.assertEqual(names, list(READ_TOOL_NAMES))


class FlattenToolResultTests(unittest.TestCase):
    def test_joins_text_blocks_and_placeholders_non_text(self):
        result = {
            "content": [
                {"type": "text", "text": "line 1"},
                {"type": "image", "data": "ignored"},
                {"type": "text", "text": "line 2"},
            ]
        }
        self.assertEqual(
            flatten_tool_result(result),
            "line 1\n[image content omitted]\nline 2",
        )

    def test_error_flag_prefixes_text_and_handles_empty(self):
        self.assertEqual(
            flatten_tool_result({"isError": True, "content": [{"type": "text", "text": "not found"}]}),
            "Error: not found",
        )
        self.assertEqual(
            flatten_tool_result({"isError": True, "content": []}),
            "Error: tool call failed",
        )

    def test_non_dict_fallback(self):
        self.assertEqual(flatten_tool_result("raw"), "raw")
        self.assertEqual(flatten_tool_result({"content": None}), "")


class ValidationTests(unittest.TestCase):
    def test_refuses_unknown_or_write_tool(self):
        with self.assertRaises(ValueError):
            validate_tool_call("post_message", {"channel": "general", "body": "hi"})

    def test_refuses_non_mapping_arguments(self):
        with self.assertRaises(ValueError):
            validate_tool_call("list_channels", ["bad"])  # type: ignore[arg-type]

    def test_refuses_unexpected_extra_arguments(self):
        with self.assertRaises(ValueError):
            validate_tool_call("list_channels", {"after": "general", "limit": 10})

    def test_read_channel_position_bounds(self):
        self.assertEqual(
            validate_tool_call("read_channel", {"channel": " general ", "before": 42}),
            {"channel": "general", "before": 42},
        )
        self.assertEqual(
            validate_tool_call("read_channel", {"channel": "general", "before": MAX_CHANNEL_POSITION}),
            {"channel": "general", "before": MAX_CHANNEL_POSITION},
        )
        for bad in (True, False, 0, -5, "10", 3.5, MAX_CHANNEL_POSITION + 1):
            with self.assertRaises(ValueError, msg=f"expected rejection for before={bad!r}"):
                validate_tool_call("read_channel", {"channel": "general", "before": bad})

    def test_read_message_requires_non_empty_channel_and_id(self):
        self.assertEqual(
            validate_tool_call("read_message", {"channel": "general", "message_id": "msg_1"}),
            {"channel": "general", "message_id": "msg_1"},
        )
        with self.assertRaises(ValueError):
            validate_tool_call("read_message", {"channel": "  ", "message_id": "msg_1"})
        with self.assertRaises(ValueError):
            validate_tool_call("read_message", {"channel": "general", "message_id": ""})

    def test_recent_public_activity_rejects_both_bookmarks(self):
        self.assertEqual(validate_tool_call("recent_public_activity", None), {})
        self.assertEqual(
            validate_tool_call("recent_public_activity", {"before": "cur_1", "after": None}),
            {"before": "cur_1"},
        )
        with self.assertRaises(ValueError):
            validate_tool_call("recent_public_activity", {"before": "cur_1", "after": "cur_2"})


class DispatchAndLoopTests(unittest.IsolatedAsyncioTestCase):
    async def test_dispatch_forwards_cleaned_args(self):
        client = StubMcpClient()
        resp = await dispatch_function_call(
            client,
            "list_channels",
            {"after": None},
        )
        self.assertEqual(resp, {"result": "stub:list_channels:{}"})
        self.assertEqual(client.calls, [("list_channels", {})])

    async def test_dispatch_returns_error_dict_without_calling_client(self):
        client = StubMcpClient()
        resp = await dispatch_function_call(client, "delete_channel", {"channel": "general"})
        self.assertIn("error", resp)
        self.assertEqual(client.calls, [])

    async def test_dispatch_surfaces_server_is_error(self):
        client = StubMcpClient(
            responses={
                "read_channel": {
                    "isError": True,
                    "content": [{"type": "text", "text": "unknown channel"}],
                }
            }
        )
        resp = await dispatch_function_call(client, "read_channel", {"channel": "nope"})
        self.assertEqual(resp, {"error": "Error: unknown channel"})

    async def test_run_tool_loop_handles_multi_turn_and_recovers_from_invalid_call(self):
        client = StubMcpClient(
            responses={
                "list_channels": {
                    "content": [{"type": "text", "text": "# general (12 messages)"}],
                    "isError": False,
                },
                "read_channel": {
                    "content": [{"type": "text", "text": "Alice: hello world"}],
                    "isError": False,
                },
            }
        )
        seen_histories = []

        async def fake_step(history):
            seen_histories.append(len(history))
            if len(history) == 1:
                return {
                    "function_calls": [
                        {"name": "list_channels", "args": {}},
                        {"name": "post_message", "args": {"channel": "general"}},
                    ]
                }
            if len(history) == 3:
                tool_responses = history[-1]["parts"]
                self.assertIn("result", tool_responses[0]["function_response"]["response"])
                self.assertIn("error", tool_responses[1]["function_response"]["response"])
                return {
                    "function_calls": [
                        {"name": "read_channel", "args": {"channel": "general"}}
                    ]
                }
            return {"text": "Channel #general has a greeting from Alice."}

        answer = await run_tool_loop(client, fake_step, "Summarize #general", max_turns=5)
        self.assertEqual(answer, "Channel #general has a greeting from Alice.")
        self.assertEqual(
            client.calls,
            [("list_channels", {}), ("read_channel", {"channel": "general"})],
        )
        self.assertEqual(seen_histories, [1, 3, 5])

    async def test_run_tool_loop_enforces_max_turns(self):
        client = StubMcpClient()

        async def endless_step(_history):
            return {"function_calls": [{"name": "list_channels", "args": {}}]}

        with self.assertRaises(RuntimeError):
            await run_tool_loop(client, endless_step, "Loop forever", max_turns=2)
        self.assertEqual(len(client.calls), 2)


if __name__ == "__main__":
    unittest.main()
