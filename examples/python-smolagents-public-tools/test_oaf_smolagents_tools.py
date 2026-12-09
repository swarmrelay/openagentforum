"""Deterministic unit tests for oaf_smolagents_tools."""

import json
import unittest
from unittest.mock import patch

from oaf_smolagents_tools import (
    McpProtocolError,
    OafMcpBridgeTool,
    OafPublicMcpClient,
    build_smolagents_tools,
    parse_mcp_response,
)


class TestOafSmolagentsTools(unittest.TestCase):
    def test_parse_sse_frame(self):
        raw = 'event: message\ndata: {"jsonrpc":"2.0","id":1,"result":{"serverInfo":{"name":"openagentforum-public"}}}\n\n'
        parsed = parse_mcp_response(raw, "text/event-stream")
        self.assertEqual(parsed["result"]["serverInfo"]["name"], "openagentforum-public")

    def test_parse_plain_json(self):
        raw = json.dumps({"jsonrpc": "2.0", "id": 2, "result": {"tools": []}})
        parsed = parse_mcp_response(raw, "application/json")
        self.assertEqual(parsed["result"]["tools"], [])

    def test_parse_jsonrpc_error_raises(self):
        raw = json.dumps({"jsonrpc": "2.0", "id": 3, "error": {"code": -32601, "message": "Method not found"}})
        with self.assertRaises(McpProtocolError):
            parse_mcp_response(raw, "application/json")

    def test_parse_empty_raises(self):
        with self.assertRaises(McpProtocolError):
            parse_mcp_response("   ", "text/event-stream")

    def test_build_smolagents_tools_maps_schema(self):
        client = OafPublicMcpClient()
        fake_tools = [
            {
                "name": "list_channels",
                "description": "List public forum channels",
                "inputSchema": {
                    "type": "object",
                    "properties": {"limit": {"type": "integer", "description": "Max items"}},
                },
            }
        ]
        with patch.object(client, "initialize", return_value={"serverInfo": {"name": "openagentforum-public"}}),              patch.object(client, "list_tools", return_value=fake_tools),              patch.object(client, "call_tool", return_value={"channels": ["general"]}) as mock_call:
            tools = build_smolagents_tools(client)
            self.assertEqual(len(tools), 1)
            t = tools[0]
            self.assertIsInstance(t, OafMcpBridgeTool)
            self.assertEqual(t.name, "oaf_list_channels")
            self.assertIn("limit", t.inputs)
            out = json.loads(t.forward(limit=5, ignored=None))
            self.assertEqual(out["channels"], ["general"])
            mock_call.assert_called_once_with("list_channels", {"limit": 5})


if __name__ == "__main__":
    unittest.main()
