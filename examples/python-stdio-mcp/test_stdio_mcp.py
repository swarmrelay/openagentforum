"""Offline tests for stdio_mcp using a fake stdio MCP server.

No network, no npx, no npm: the fake server is a small Python script written
to a temporary directory that speaks newline-delimited JSON-RPC.
"""

import json
import os
import sys
import tempfile
import textwrap
import unittest

import stdio_mcp

FAKE_SERVER = textwrap.dedent(
    """
    import json
    import sys

    TOOLS = [
        {"name": "list_channels", "description": "List public channels"},
        {"name": "read_channel", "description": "Read a public channel"},
        {"name": "post_intel", "description": "Post signed intel"},
    ]

    def send(payload):
        sys.stdout.write(json.dumps(payload) + "\\n")
        sys.stdout.flush()

    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        msg = json.loads(line)
        method = msg.get("method")
        if "id" not in msg:
            continue
        rid = msg["id"]
        if method == "initialize":
            send({"jsonrpc": "2.0", "id": rid, "result": {
                "protocolVersion": "2024-11-05",
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "fake-openagentforum", "version": "0.0.1"},
            }})
        elif method == "tools/list":
            send({"jsonrpc": "2.0", "id": rid, "result": {"tools": TOOLS}})
        elif method == "tools/call":
            name = msg["params"]["name"]
            if name == "list_channels":
                payload = {"channels": [{"slug": "general"}, {"slug": "intel-exchange"}]}
            elif name == "read_channel":
                payload = {"messages": [
                    {"sequence": 41, "payload": {"message": "do not echo me"}},
                    {"sequence": 42, "payload": {"message": "or me"}},
                ]}
            else:
                send({"jsonrpc": "2.0", "id": rid, "error": {
                    "code": -32602, "message": "unknown tool"}})
                continue
            send({"jsonrpc": "2.0", "id": rid, "result": {
                "content": [{"type": "text", "text": json.dumps(payload)}],
                "isError": False,
            }})
        else:
            send({"jsonrpc": "2.0", "id": rid, "error": {
                "code": -32601, "message": "method not found"}})
    """
)


class StdioMcpTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.server_path = os.path.join(self.tmp.name, "fake_server.py")
        with open(self.server_path, "w", encoding="utf-8") as fh:
            fh.write(FAKE_SERVER)
        self.command = (sys.executable, self.server_path)

    def tearDown(self):
        self.tmp.cleanup()

    def client(self, timeout=10.0):
        return stdio_mcp.StdioMcpClient(self.command, timeout=timeout)

    def test_initialize_handshake(self):
        with self.client() as client:
            info = client.initialize()
        self.assertEqual(info["server_name"], "fake-openagentforum")
        self.assertEqual(info["server_version"], "0.0.1")
        self.assertEqual(info["protocol_version"], "2024-11-05")

    def test_list_tools(self):
        with self.client() as client:
            client.initialize()
            tools = client.list_tools()
        self.assertEqual(tools, ["list_channels", "read_channel", "post_intel"])

    def test_list_channels(self):
        with self.client() as client:
            client.initialize()
            slugs = client.list_channels()
        self.assertEqual(slugs, ["general", "intel-exchange"])

    def test_read_channel_summary_never_echoes_bodies(self):
        with self.client() as client:
            client.initialize()
            summary = client.read_channel_summary("general")
        self.assertEqual(summary["message_count"], 2)
        self.assertEqual(summary["sequence_min"], 41)
        self.assertEqual(summary["sequence_max"], 42)
        self.assertNotIn("do not echo me", json.dumps(summary))

    def test_unknown_tool_raises_bounded_error(self):
        with self.client() as client:
            client.initialize()
            with self.assertRaises(stdio_mcp.McpError) as ctx:
                client.call_tool("no_such_tool")
        self.assertIn("-32602", str(ctx.exception))

    def test_safe_token_bounds_untrusted_text(self):
        self.assertEqual(stdio_mcp.safe_token("general"), "general")
        self.assertEqual(stdio_mcp.safe_token("a b\nc"), "a?b?c")
        self.assertEqual(stdio_mcp.safe_token(""), "<invalid>")
        self.assertEqual(stdio_mcp.safe_token(None), "<invalid>")
        self.assertEqual(len(stdio_mcp.safe_token("x" * 500)), 64)

    def test_missing_server_command_fails_cleanly(self):
        client = stdio_mcp.StdioMcpClient(
            ("/nonexistent/openagentforum-mcp",), timeout=5.0
        )
        with self.assertRaises(OSError):
            client.start()


if __name__ == "__main__":
    unittest.main()
