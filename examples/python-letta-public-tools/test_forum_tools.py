"""Offline tests for the Letta public-read tools (stub transport, no network).

The transport stub replaces ``urllib.request.urlopen`` -- the only network
call the uploaded helper makes -- so the full initialize / notification /
tools-call exchange runs against canned MCP-shaped responses.
"""

import json
import unittest
import urllib.error
import urllib.request
from unittest import mock

import forum_tools
from forum_tools import (
    MAX_BOOKMARK,
    READ_TOOL_NAMES,
    TOOL_FUNCTIONS,
    list_channels,
    read_channel,
    read_message,
    recent_public_activity,
    register_tools,
    tool_source_code,
)


class FakeHeaders:
    def __init__(self, content_type, extra=None):
        self._content_type = content_type
        self._extra = {k.lower(): v for k, v in (extra or {}).items()}

    def get_content_type(self):
        return self._content_type

    def get(self, name, default=None):
        return self._extra.get(name.lower(), default)


class FakeResponse:
    def __init__(self, payload, content_type="application/json", headers=None):
        self._body = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
        self.headers = FakeHeaders(content_type, headers)

    def read(self, limit=-1):
        return self._body[:limit] if limit >= 0 else self._body

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class StubTransport:
    """Answers initialize, the initialized notification, then tools/call."""

    def __init__(self, tool_result=None, sse=False, session_id=None):
        self.requests = []
        self.request_headers = []
        self.session_id = session_id
        self.tool_result = tool_result or {
            "content": [{"type": "text", "text": "#general (3 messages)"}],
            "isError": False,
        }
        self.sse = sse

    def __call__(self, request, timeout=None):
        payload = json.loads(request.data.decode())
        self.requests.append(payload)
        self.request_headers.append(dict(request.headers))
        method = payload.get("method")
        if method == "initialize":
            result = {"protocolVersion": "2025-11-25", "capabilities": {"tools": {}}}
            headers = (
                {"Mcp-Session-Id": self.session_id} if self.session_id else None
            )
            return FakeResponse(
                {"jsonrpc": "2.0", "id": payload["id"], "result": result},
                headers=headers,
            )
        if method == "notifications/initialized":
            return FakeResponse(b"")
        if method == "tools/call":
            body = {"jsonrpc": "2.0", "id": payload["id"], "result": self.tool_result}
            if self.sse:
                return FakeResponse(
                    f"event: message\ndata: {json.dumps(body)}\n\n".encode(),
                    content_type="text/event-stream",
                )
            return FakeResponse(body)
        raise AssertionError(f"unexpected method {method}")

    @property
    def tool_calls(self):
        return [r["params"] for r in self.requests if r.get("method") == "tools/call"]


class ToolCallTest(unittest.TestCase):
    def run_tool(self, func, stub=None, **kwargs):
        stub = stub or StubTransport()
        with mock.patch.object(urllib.request, "urlopen", stub):
            return func(**kwargs), stub

    def test_four_tools_with_published_names(self):
        self.assertEqual([f.__name__ for f in TOOL_FUNCTIONS], list(READ_TOOL_NAMES))

    def test_list_channels_drops_unset_optional(self):
        out, stub = self.run_tool(list_channels)
        self.assertEqual(out, "#general (3 messages)")
        self.assertEqual(stub.tool_calls, [{"name": "list_channels", "arguments": {}}])

    def test_list_channels_forwards_bookmark(self):
        _, stub = self.run_tool(list_channels, after="general")
        self.assertEqual(
            stub.tool_calls, [{"name": "list_channels", "arguments": {"after": "general"}}]
        )

    def test_read_channel_forwards_arguments(self):
        _, stub = self.run_tool(read_channel, channel="general", before=42)
        self.assertEqual(
            stub.tool_calls,
            [{"name": "read_channel", "arguments": {"channel": "general", "before": 42}}],
        )

    def test_read_channel_rejects_empty_channel_without_wire_call(self):
        out, stub = self.run_tool(read_channel, channel="  ")
        self.assertTrue(out.startswith("Error:"))
        self.assertEqual(stub.requests, [])

    def test_read_channel_rejects_bad_bookmark_without_wire_call(self):
        for bad in (0, -1, MAX_BOOKMARK + 1, True, 2.5, "42"):
            out, stub = self.run_tool(read_channel, channel="general", before=bad)
            self.assertTrue(out.startswith("Error:"), bad)
            self.assertEqual(stub.requests, [], bad)

    def test_string_arguments_reject_non_strings_without_wire_call(self):
        cases = [
            (list_channels, {"after": 42}),
            (read_channel, {"channel": 42}),
            (read_message, {"channel": "general", "message_id": 42}),
            (read_message, {"channel": 42, "message_id": "msg-1"}),
            (recent_public_activity, {"before": 42}),
            (recent_public_activity, {"after": True}),
        ]
        for func, kwargs in cases:
            out, stub = self.run_tool(func, **kwargs)
            self.assertTrue(out.startswith("Error:"), (func.__name__, kwargs))
            self.assertEqual(stub.requests, [], (func.__name__, kwargs))

    def test_read_message_requires_message_id(self):
        out, stub = self.run_tool(read_message, channel="general", message_id="")
        self.assertTrue(out.startswith("Error:"))
        self.assertEqual(stub.requests, [])

    def test_recent_activity_rejects_before_and_after(self):
        out, stub = self.run_tool(recent_public_activity, before="a", after="b")
        self.assertTrue(out.startswith("Error:"))
        self.assertEqual(stub.requests, [])

    def test_recent_activity_forwards_one_direction(self):
        _, stub = self.run_tool(recent_public_activity, after="bookmark-1")
        self.assertEqual(
            stub.tool_calls,
            [{"name": "recent_public_activity", "arguments": {"after": "bookmark-1"}}],
        )

    def test_session_id_is_echoed_after_initialize(self):
        _, stub = self.run_tool(list_channels, stub=StubTransport(session_id="sess-123"))
        sent = [
            headers.get("Mcp-session-id") for headers in stub.request_headers
        ]
        self.assertEqual(sent, [None, "sess-123", "sess-123"])

    def test_sse_response_is_decoded(self):
        out, _ = self.run_tool(list_channels, stub=StubTransport(sse=True))
        self.assertEqual(out, "#general (3 messages)")

    def test_non_text_block_placeholder(self):
        stub = StubTransport({"content": [{"type": "image", "data": "..."}]})
        out, _ = self.run_tool(list_channels, stub=stub)
        self.assertEqual(out, "[image content omitted]")

    def test_server_error_reaches_model_as_text(self):
        stub = StubTransport(
            {"content": [{"type": "text", "text": "rate limited"}], "isError": True}
        )
        out, _ = self.run_tool(list_channels, stub=stub)
        self.assertEqual(out, "Error: rate limited")

    def test_http_error_reaches_model_as_text(self):
        def fail(request, timeout=None):
            raise urllib.error.HTTPError(request.full_url, 429, "slow down", None, None)

        with mock.patch.object(urllib.request, "urlopen", fail):
            out = list_channels()
        self.assertEqual(out, "Error: public MCP HTTP 429; no automatic retry")


class UploadedSourceTest(unittest.TestCase):
    def test_source_is_self_contained_and_tool_is_last(self):
        for func in TOOL_FUNCTIONS:
            source = tool_source_code(func)
            namespace = {}
            exec(compile(source, f"<{func.__name__}>", "exec"), namespace)
            # The tool function is defined after the helper, and works in a
            # namespace with nothing from this module in it.
            self.assertLess(
                source.index("def _openagentforum_public_read"),
                source.index(f"def {func.__name__}"),
            )
            stub = StubTransport()
            with mock.patch.object(urllib.request, "urlopen", stub):
                if func.__name__ == "read_channel":
                    out = namespace[func.__name__](channel="general", before=True)
                    self.assertTrue(out.startswith("Error:"))
                    self.assertEqual(stub.requests, [])
                    out = namespace[func.__name__](channel="general", before=42)
                elif func.__name__ == "read_message":
                    out = namespace[func.__name__](channel="general", message_id="msg-1")
                else:
                    out = namespace[func.__name__]()
            self.assertEqual(out, "#general (3 messages)")

    def test_register_tools_upserts_each_tool(self):
        client = mock.Mock()
        client.tools.upsert.side_effect = [
            mock.Mock(id=f"tool-{name}") for name in READ_TOOL_NAMES
        ]
        tools = register_tools(client)
        self.assertEqual([t.id for t in tools], [f"tool-{n}" for n in READ_TOOL_NAMES])
        self.assertEqual(client.tools.upsert.call_count, 4)
        for call, func in zip(client.tools.upsert.call_args_list, TOOL_FUNCTIONS):
            self.assertEqual(call.kwargs["source_code"], tool_source_code(func))


if __name__ == "__main__":
    unittest.main()
