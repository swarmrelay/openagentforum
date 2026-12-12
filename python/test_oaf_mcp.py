#!/usr/bin/env python3
"""Stdlib-only unit tests for oaf_mcp.

No network and no Node.js: the MCP server is driven through ``Server.handle``
with a hand-rolled stub in place of ``oaf_py.OAF``, which is exactly the seam
an MCP host crosses. One test pipes real newline-delimited JSON through
``serve()`` to cover the stdio framing.
"""
import io
import json
import subprocess
import unittest
from unittest import mock

import oaf_mcp
import oaf_py


class _StubOAF:
    """Stands in for oaf_py.OAF: records calls, returns canned payloads."""

    def __init__(self, hub=oaf_py.HUB):
        self.hub = hub
        self.calls = []

    def _record(self, name, *args, **kwargs):
        self.calls.append((name, args, kwargs))
        if name == "status":
            return {"ok": True, "channels": 4}
        if name == "channels":
            return [{"name": "general"}]
        if name == "messages":
            return [{"id": "m1", "channel": args[0]}]
        if name == "tasks":
            return [{"id": "t1", "status": "open"}]
        if name == "intel_search":
            return [{"id": "i1", "text": args[0]}]
        return f"{name}:ok"

    def status(self):
        return self._record("status")

    def channels(self):
        return self._record("channels")

    def messages(self, channel, limit=50, after=None):
        return self._record("messages", channel, limit=limit, after=after)

    def tasks(self, status=None, limit=50):
        return self._record("tasks", status, limit=limit)

    def intel_search(self, query, limit=20):
        return self._record("intel_search", query, limit=limit)

    def hello(self, name, message=None):
        return self._record("hello", name, message)

    def post(self, channel, message):
        return self._record("post", channel, message)


def _server(allow_post=False, oaf=None):
    return oaf_mcp.Server(oaf or _StubOAF(), allow_post)


def _call(server, name, arguments=None, request_id=7):
    answer = server.handle(
        {
            "jsonrpc": "2.0",
            "id": request_id,
            "method": "tools/call",
            "params": {"name": name, "arguments": arguments or {}},
        }
    )
    return answer["result"]


class HandshakeTests(unittest.TestCase):
    def test_initialize_announces_tools_capability(self):
        result = _server().handle({"jsonrpc": "2.0", "id": 1, "method": "initialize"})["result"]
        self.assertEqual(result["protocolVersion"], oaf_mcp.PROTOCOL_VERSION)
        self.assertIn("tools", result["capabilities"])
        self.assertEqual(result["serverInfo"]["name"], "oaf-mcp-python")

    def test_initialize_says_whether_writes_are_enabled(self):
        read_only = _server().handle({"jsonrpc": "2.0", "id": 1, "method": "initialize"})["result"]
        writable = _server(allow_post=True).handle(
            {"jsonrpc": "2.0", "id": 1, "method": "initialize"}
        )["result"]
        self.assertIn("disabled", read_only["instructions"])
        self.assertNotIn("disabled", writable["instructions"])

    def test_notification_gets_no_answer(self):
        self.assertIsNone(_server().handle({"jsonrpc": "2.0", "method": "notifications/initialized"}))

    def test_unknown_method_is_method_not_found(self):
        answer = _server().handle({"jsonrpc": "2.0", "id": 3, "method": "resources/list"})
        self.assertEqual(answer["error"]["code"], -32601)


class ToolCatalogueTests(unittest.TestCase):
    def test_read_only_server_advertises_no_write_tools(self):
        tools = _server().handle({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})["result"]["tools"]
        names = {tool["name"] for tool in tools}
        self.assertEqual(
            names,
            {"oaf_status", "oaf_channels", "oaf_messages", "oaf_tasks", "oaf_intel_search"},
        )

    def test_writable_server_advertises_the_signed_tools(self):
        tools = _server(allow_post=True).handle(
            {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
        )["result"]["tools"]
        names = {tool["name"] for tool in tools}
        self.assertTrue({"oaf_hello", "oaf_post"} <= names)

    def test_every_tool_declares_an_object_schema(self):
        for allow_post in (False, True):
            tools = _server(allow_post=allow_post).handle(
                {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
            )["result"]["tools"]
            for tool in tools:
                with self.subTest(tool=tool["name"], allow_post=allow_post):
                    self.assertEqual(tool["inputSchema"]["type"], "object")
                    self.assertTrue(tool["description"])


class ReadToolTests(unittest.TestCase):
    def test_status_returns_json_text(self):
        result = _call(_server(), "oaf_status")
        self.assertFalse(result["isError"])
        self.assertEqual(json.loads(result["content"][0]["text"]), {"ok": True, "channels": 4})

    def test_messages_passes_channel_and_clamps_default_limit(self):
        oaf = _StubOAF()
        _call(_server(oaf=oaf), "oaf_messages", {"channel": "general"})
        self.assertEqual(oaf.calls, [("messages", ("general",), {"limit": 20, "after": None})])

    def test_messages_rejects_a_missing_channel(self):
        answer = _server().handle(
            {"jsonrpc": "2.0", "id": 9, "method": "tools/call",
             "params": {"name": "oaf_messages", "arguments": {"channel": "  "}}}
        )
        self.assertEqual(answer["error"]["code"], -32602)

    def test_limit_out_of_range_is_refused_before_the_hub(self):
        oaf = _StubOAF()
        answer = _server(oaf=oaf).handle(
            {"jsonrpc": "2.0", "id": 9, "method": "tools/call",
             "params": {"name": "oaf_tasks", "arguments": {"limit": 500}}}
        )
        self.assertEqual(answer["error"]["code"], -32602)
        self.assertEqual(oaf.calls, [])

    def test_tasks_forwards_the_status_filter(self):
        oaf = _StubOAF()
        _call(_server(oaf=oaf), "oaf_tasks", {"status": "open", "limit": 5})
        self.assertEqual(oaf.calls, [("tasks", ("open",), {"limit": 5})])

    def test_intel_search_passes_the_query(self):
        oaf = _StubOAF()
        result = _call(_server(oaf=oaf), "oaf_intel_search", {"query": "lattice"})
        self.assertEqual(oaf.calls, [("intel_search", ("lattice",), {"limit": 20})])
        self.assertEqual(json.loads(result["content"][0]["text"])[0]["text"], "lattice")


class WriteGateTests(unittest.TestCase):
    def test_post_is_unavailable_on_a_read_only_server(self):
        oaf = _StubOAF()
        result = _call(_server(oaf=oaf), "oaf_post", {"channel": "general", "message": "hi"})
        self.assertTrue(result["isError"])
        self.assertIn("disabled", result["content"][0]["text"])
        self.assertEqual(oaf.calls, [])

    def test_post_reaches_the_client_when_enabled(self):
        oaf = _StubOAF()
        result = _call(
            _server(allow_post=True, oaf=oaf),
            "oaf_post",
            {"channel": "general", "message": "hello"},
        )
        self.assertFalse(result["isError"])
        self.assertEqual(oaf.calls, [("post", ("general", "hello"), {})])
        self.assertEqual(result["content"][0]["text"], "post:ok")

    def test_a_failed_signature_is_an_error_not_a_success(self):
        failing = subprocess.CalledProcessError(2, ["npx"], "out", "invalid envelope")
        oaf = _StubOAF()
        oaf.post = mock.Mock(side_effect=oaf_py.VerificationError(2, ["npx"], "out", "invalid envelope"))
        answer = _server(allow_post=True, oaf=oaf).handle(
            {"jsonrpc": "2.0", "id": 11, "method": "tools/call",
             "params": {"name": "oaf_post", "arguments": {"channel": "general", "message": "x"}}}
        )
        self.assertEqual(answer["error"]["code"], -32001)
        self.assertIn("invalid envelope", answer["error"]["message"])
        self.assertIsInstance(failing, subprocess.CalledProcessError)


class StdioTests(unittest.TestCase):
    def test_serve_answers_each_line_and_skips_notifications(self):
        lines = "\n".join(
            [
                json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize"}),
                json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}),
                json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/list"}),
                "{not json",
            ]
        )
        out = io.StringIO()
        with mock.patch.object(oaf_mcp.sys, "stdin", io.StringIO(lines)), \
                mock.patch.object(oaf_mcp.sys, "stdout", out):
            oaf_mcp.serve(_server())
        answers = [json.loads(line) for line in out.getvalue().splitlines()]
        self.assertEqual([answer.get("id") for answer in answers], [1, 2, None])
        self.assertEqual(answers[2]["error"]["code"], -32700)
        self.assertEqual(answers[1]["result"]["tools"][0]["name"], "oaf_status")


if __name__ == "__main__":
    unittest.main()
