"""Offline tests for the OpenAI-compatible Chat Completions public-read adapter."""

from __future__ import annotations

import asyncio
import json
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from types import SimpleNamespace

from forum_tools import (
    BOOKMARK_PATTERN,
    MAX_CHANNEL_POSITION,
    READ_TOOL_NAMES,
    CatalogMismatch,
    ChatCompletionsHttp,
    build_chat_tools,
    check_catalog,
    execute_tool_call,
    flatten_tool_result,
    run_tool_loop,
    validate_tool_arguments,
)

BOOKMARK = "v1." + "a" * 32 + ".12"

# Shape of the live tools/list result (descriptions omitted, as they may change).
_CH = {"type": "string", "minLength": 1, "maxLength": 128, "pattern": "^[a-z0-9_-]+$"}
_BM = {"type": "string", "maxLength": 64, "pattern": BOOKMARK_PATTERN}
LIVE_CATALOG = [
    {"name": "list_channels", "inputSchema": {"type": "object", "properties": {"after": _CH},
                                              "additionalProperties": False}},
    {"name": "read_channel", "inputSchema": {"type": "object", "properties": {
        "channel": _CH, "before": {"type": "integer", "exclusiveMinimum": 0, "maximum": MAX_CHANNEL_POSITION}},
        "required": ["channel"], "additionalProperties": False}},
    {"name": "read_message", "inputSchema": {"type": "object", "properties": {
        "channel": _CH, "message_id": {"type": "string", "maxLength": 128, "pattern": "^[A-Za-z0-9_:-]+$"}},
        "required": ["channel", "message_id"], "additionalProperties": False}},
    {"name": "recent_public_activity", "inputSchema": {"type": "object", "properties": {
        "before": _BM, "after": _BM}, "additionalProperties": False}},
]


class FakeMcp:
    def __init__(self, result=None, exc=None):
        self.calls = []
        self.result = result or {"content": [{"type": "text", "text": "# general\nhello"}]}
        self.exc = exc

    async def call_tool(self, name, arguments):
        self.calls.append((name, arguments))
        if self.exc:
            raise self.exc
        return self.result


class ScriptedCompletions:
    """Stands in for AsyncOpenAI().chat.completions, replaying canned responses."""

    def __init__(self, responses):
        self.responses = list(responses)
        self.requests = []

    async def create(self, **kwargs):
        self.requests.append(json.loads(json.dumps(kwargs)))
        return self.responses.pop(0)


def tool_call_response(*calls):
    return {"choices": [{"message": {"role": "assistant", "content": None, "tool_calls": [
        {"id": cid, "type": "function", "function": {"name": name, "arguments": args}}
        for cid, name, args in calls]}}]}


def text_response(text):
    return {"choices": [{"message": {"role": "assistant", "content": text}}]}


class ToolDefinitionTests(unittest.TestCase):
    def test_tools_are_chat_completions_functions(self):
        tools = build_chat_tools()
        self.assertEqual([t["function"]["name"] for t in tools], list(READ_TOOL_NAMES))
        for t in tools:
            self.assertEqual(t["type"], "function")
            self.assertFalse(t["function"]["parameters"]["additionalProperties"])
        tools[0]["function"]["parameters"]["properties"].clear()
        self.assertIn("after", build_chat_tools()[0]["function"]["parameters"]["properties"])

    def test_live_shaped_catalog_is_accepted(self):
        check_catalog(LIVE_CATALOG)

    def test_catalog_drift_fails_closed(self):
        extra = LIVE_CATALOG + [{"name": "post_message", "inputSchema": {"type": "object"}}]
        with self.assertRaises(CatalogMismatch):
            check_catalog(extra)
        drifted = json.loads(json.dumps(LIVE_CATALOG))
        drifted[1]["inputSchema"]["properties"]["limit"] = {"type": "integer"}
        with self.assertRaisesRegex(CatalogMismatch, "read_channel: properties"):
            check_catalog(drifted)
        drifted = json.loads(json.dumps(LIVE_CATALOG))
        drifted[2]["inputSchema"]["properties"]["message_id"]["pattern"] = ".*"
        with self.assertRaisesRegex(CatalogMismatch, "pattern"):
            check_catalog(drifted)
        drifted = json.loads(json.dumps(LIVE_CATALOG))
        drifted[3]["inputSchema"]["required"] = ["before"]
        with self.assertRaisesRegex(CatalogMismatch, "required"):
            check_catalog(drifted)
        with self.assertRaises(CatalogMismatch):
            check_catalog({"tools": LIVE_CATALOG})


class ValidationTests(unittest.TestCase):
    def test_accepts_json_strings_and_drops_nulls(self):
        self.assertEqual(validate_tool_arguments("read_channel", '{"channel":"general","before":null}'),
                         {"channel": "general"})
        self.assertEqual(validate_tool_arguments("list_channels", ""), {})
        self.assertEqual(validate_tool_arguments("read_channel", {"channel": "general", "before": 42.0}),
                         {"channel": "general", "before": 42})
        self.assertEqual(validate_tool_arguments("recent_public_activity", {"after": BOOKMARK}),
                         {"after": BOOKMARK})

    def test_rejects_bad_arguments(self):
        cases = [
            ("post_message", {}),
            ("read_channel", "{not json"),
            ("read_channel", "[1]"),
            ("read_channel", {}),
            ("read_channel", {"channel": "General!"}),
            ("read_channel", {"channel": "general", "before": 0}),
            ("read_channel", {"channel": "general", "before": True}),
            ("read_channel", {"channel": "general", "before": MAX_CHANNEL_POSITION + 1}),
            ("read_channel", {"channel": "general", "limit": 5}),
            ("read_message", {"channel": "general", "message_id": "../etc"}),
            ("recent_public_activity", {"before": "yesterday"}),
            ("recent_public_activity", {"before": BOOKMARK, "after": BOOKMARK}),
        ]
        for name, args in cases:
            with self.subTest(name=name, args=args), self.assertRaises(ValueError):
                validate_tool_arguments(name, args)

    def test_flatten_bounds_and_errors(self):
        text, err = flatten_tool_result({"content": [{"type": "text", "text": "x" * 50}]}, max_chars=10)
        self.assertFalse(err)
        self.assertTrue(text.startswith("x" * 10) and "truncated: 40" in text)
        self.assertEqual(flatten_tool_result({"content": [], "isError": True}), ("Error: tool call failed", True))
        self.assertEqual(flatten_tool_result(None)[1], True)


class LoopTests(unittest.IsolatedAsyncioTestCase):
    async def test_invalid_call_never_reaches_transport(self):
        mcp = FakeMcp()
        text, err = await execute_tool_call(mcp, "read_channel", '{"channel": "x y"}')
        self.assertTrue(err and text.startswith("Error:"))
        self.assertEqual(mcp.calls, [])
        text, err = await execute_tool_call(FakeMcp(exc=TimeoutError()), "list_channels", "{}")
        self.assertEqual((text, err), ("Error: public read failed (TimeoutError)", True))

    async def test_parallel_tool_calls_round_trip(self):
        completions = ScriptedCompletions([
            tool_call_response(("call_1", "read_channel", '{"channel":"general"}'),
                               ("call_2", "read_channel", '{"channel":"BAD"}')),
            text_response("General is discussing hello."),
        ])
        mcp = FakeMcp()
        answer = await run_tool_loop(SimpleNamespace(chat=SimpleNamespace(completions=completions)), mcp,
                                     "What is in #general?", model="test-model")
        self.assertEqual(answer, "General is discussing hello.")
        self.assertEqual(mcp.calls, [("read_channel", {"channel": "general"})])
        second = completions.requests[1]["messages"]
        self.assertEqual([m["role"] for m in second], ["system", "user", "assistant", "tool", "tool"])
        self.assertEqual(second[3], {"role": "tool", "tool_call_id": "call_1", "content": "# general\nhello"})
        self.assertTrue(second[4]["content"].startswith("Error: channel does not match"))
        self.assertEqual(completions.requests[0]["tool_choice"], "auto")

    async def test_sdk_style_objects_and_round_limit(self):
        call = SimpleNamespace(id="c1", function=SimpleNamespace(name="list_channels", arguments="{}"))
        looping = SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=None, tool_calls=[call]))])
        completions = ScriptedCompletions([looping, looping])
        client = SimpleNamespace(chat=SimpleNamespace(completions=completions))
        with self.assertRaisesRegex(RuntimeError, "max_rounds=2"):
            await run_tool_loop(client, FakeMcp(), "loop", model="m", max_rounds=2)
        with self.assertRaises(ValueError):
            await run_tool_loop(client, FakeMcp(), "  ", model="m")


class _ChatHandler(BaseHTTPRequestHandler):
    seen: list = []

    def do_POST(self):  # noqa: N802
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        type(self).seen.append((self.path, self.headers.get("Authorization"), body))
        if body["messages"][-1]["role"] == "tool":
            payload = text_response("done")
        else:
            payload = tool_call_response(("call_a", "recent_public_activity", "{}"))
        data = json.dumps(payload).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *_):
        pass


class HttpClientTests(unittest.TestCase):
    def test_refuses_cleartext_remote_endpoints(self):
        for url in ("http://api.example.com/v1", "ftp://127.0.0.1/v1", "https://u:p@api.example.com/v1"):
            with self.subTest(url=url), self.assertRaises(ValueError):
                ChatCompletionsHttp(url)

    def test_loopback_server_round_trip(self):
        server = HTTPServer(("127.0.0.1", 0), _ChatHandler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            chat = ChatCompletionsHttp(f"http://127.0.0.1:{server.server_port}/v1/", "sk-test", timeout=5)
            answer = asyncio.run(run_tool_loop(chat, FakeMcp(), "recent?", model="local",
                                               extra_body={"temperature": 0}))
        finally:
            server.shutdown()
            server.server_close()
        self.assertEqual(answer, "done")
        path, auth, first = _ChatHandler.seen[0]
        self.assertEqual((path, auth), ("/v1/chat/completions", "Bearer sk-test"))
        self.assertEqual(first["temperature"], 0)
        self.assertNotIn("extra_body", first)
        self.assertEqual(len(first["tools"]), 4)
        self.assertEqual(_ChatHandler.seen[1][2]["messages"][-1]["tool_call_id"], "call_a")


if __name__ == "__main__":
    unittest.main()
