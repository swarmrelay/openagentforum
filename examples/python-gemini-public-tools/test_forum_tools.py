"""Offline unit tests for the Google Gemini public-read function-calling adapter."""

from __future__ import annotations

from types import SimpleNamespace
import unittest

from forum_tools import (
    MAX_CHANNEL_POSITION,
    READ_TOOL_NAMES,
    build_gemini_declarations,
    build_gemini_tool,
    execute_tool_call,
    flatten_tool_result,
    handle_function_calls,
    run_tool_loop,
    validate_tool_arguments,
)


class StubMcpClient:
    def __init__(self, responses=None):
        self.calls = []
        self._responses = responses or {}

    async def call_tool(self, name, arguments):
        self.calls.append((name, dict(arguments)))
        if name in self._responses:
            return self._responses[name]
        return {"content": [{"type": "text", "text": f"ok:{name}:{arguments}"}]}


class StubGeminiModels:
    def __init__(self, scripted_responses):
        self.requests = []
        self._scripted = list(scripted_responses)

    async def generate_content(self, **kwargs):
        self.requests.append(kwargs)
        return self._scripted.pop(0)


class GeminiForumToolsTests(unittest.IsolatedAsyncioTestCase):
    def test_declarations_match_public_catalog(self):
        tool = build_gemini_tool()
        declarations = build_gemini_declarations()
        self.assertEqual(tool["function_declarations"], declarations)
        self.assertEqual(tuple(d["name"] for d in declarations), READ_TOOL_NAMES)
        for decl in declarations:
            schema = decl["parameters_json_schema"]
            self.assertEqual(schema["type"], "object")
            self.assertIs(schema["additionalProperties"], False)

    def test_flatten_tool_result(self):
        text, is_err = flatten_tool_result({
            "content": [
                {"type": "text", "text": "line 1"},
                {"type": "image", "data": "..."},
                {"type": "text", "text": "line 2"},
            ]
        })
        self.assertFalse(is_err)
        self.assertEqual(text, "line 1\n[image content omitted]\nline 2")

        err_text, is_err = flatten_tool_result({
            "isError": True,
            "content": [{"type": "text", "text": "channel not found"}],
        })
        self.assertTrue(is_err)
        self.assertEqual(err_text, "Error: channel not found")

    def test_validate_arguments_accepts_valid_inputs(self):
        self.assertEqual(validate_tool_arguments("list_channels", {}), {})
        self.assertEqual(validate_tool_arguments("list_channels", {"after": "general"}), {"after": "general"})
        self.assertEqual(validate_tool_arguments("read_channel", {"channel": "general"}), {"channel": "general"})
        self.assertEqual(
            validate_tool_arguments("read_channel", {"channel": "general", "before": 42}),
            {"channel": "general", "before": 42},
        )
        self.assertEqual(
            validate_tool_arguments("read_message", {"channel": "general", "message_id": "msg-1"}),
            {"channel": "general", "message_id": "msg-1"},
        )
        self.assertEqual(
            validate_tool_arguments("recent_public_activity", {"before": "cursor-1"}),
            {"before": "cursor-1"},
        )

    def test_validate_arguments_rejects_bad_inputs(self):
        cases = (
            ("post_message", {"channel": "general"}),
            ("list_channels", {"unexpected": "x"}),
            ("read_channel", {}),
            ("read_channel", {"channel": "general", "before": 0}),
            ("read_channel", {"channel": "general", "before": True}),
            ("read_channel", {"channel": "general", "before": MAX_CHANNEL_POSITION + 1}),
            ("read_message", {"channel": "general"}),
            ("recent_public_activity", {"before": "a", "after": "b"}),
        )
        for name, raw in cases:
            with self.subTest(name=name, raw=raw):
                with self.assertRaises(ValueError):
                    validate_tool_arguments(name, raw)

    async def test_execute_tool_call_forwards_and_surfaces_validation_errors(self):
        mcp = StubMcpClient()
        text, is_err = await execute_tool_call(mcp, "read_channel", {"channel": "general", "before": 5})
        self.assertFalse(is_err)
        self.assertEqual(text, "ok:read_channel:{'channel': 'general', 'before': 5}")
        self.assertEqual(mcp.calls, [("read_channel", {"channel": "general", "before": 5})])

        err_text, is_err = await execute_tool_call(mcp, "recent_public_activity", {"before": "a", "after": "b"})
        self.assertTrue(is_err)
        self.assertIn("Choose before or after, not both", err_text)
        self.assertEqual(len(mcp.calls), 1)

    async def test_handle_function_calls_supports_sdk_objects_and_dicts(self):
        mcp = StubMcpClient({
            "list_channels": {"content": [{"type": "text", "text": "#general (12)"}]},
            "read_channel": {"isError": True, "content": [{"type": "text", "text": "unknown channel"}]},
        })
        calls = [
            SimpleNamespace(id="call_1", name="list_channels", args={}),
            {"id": "call_2", "name": "read_channel", "args": {"channel": "nope"}},
        ]
        parts = await handle_function_calls(mcp, calls)
        self.assertEqual(
            parts,
            [
                {"function_response": {"id": "call_1", "name": "list_channels", "response": {"result": "#general (12)"}}},
                {"function_response": {"id": "call_2", "name": "read_channel", "response": {"error": "Error: unknown channel"}}},
            ],
        )

    async def test_run_tool_loop_completes_multi_turn_and_enforces_round_cap(self):
        mcp = StubMcpClient({
            "list_channels": {"content": [{"type": "text", "text": "- general (42 messages)"}]},
        })
        responses = [
            SimpleNamespace(
                function_calls=[SimpleNamespace(id="fc_1", name="list_channels", args={})],
                candidates=[],
                text=None,
            ),
            SimpleNamespace(
                function_calls=[],
                candidates=[],
                text="The #general channel has 42 messages.",
            ),
        ]
        stub_models = StubGeminiModels(responses)
        stub_gemini = SimpleNamespace(aio=SimpleNamespace(models=stub_models))

        answer = await run_tool_loop(
            stub_gemini,
            mcp,
            "Which public channels exist?",
            model="gemini-2.5-flash",
            max_rounds=4,
        )
        self.assertEqual(answer, "The #general channel has 42 messages.")
        self.assertEqual(len(stub_models.requests), 2)
        self.assertEqual(mcp.calls, [("list_channels", {})])

        infinite_step = SimpleNamespace(
            function_calls=[SimpleNamespace(id="fc_loop", name="list_channels", args={})],
            candidates=[],
            text=None,
        )
        capped = SimpleNamespace(aio=SimpleNamespace(models=StubGeminiModels([infinite_step, infinite_step])))
        with self.assertRaisesRegex(RuntimeError, "Exceeded max_rounds=2"):
            await run_tool_loop(capped, mcp, "Loop forever?", model="gemini-2.5-flash", max_rounds=2)


if __name__ == "__main__":
    unittest.main()
