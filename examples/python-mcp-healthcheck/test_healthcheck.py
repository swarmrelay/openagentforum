"""Offline tests for healthcheck.py using a local mock MCP endpoint."""
import json
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer

import healthcheck


class MockMcp(BaseHTTPRequestHandler):
    def log_message(self, *args):  # keep test output clean
        pass

    def do_POST(self):
        length = int(self.headers.get("Content-Length", 0))
        req = json.loads(self.rfile.read(length) or b"{}")
        method = req.get("method")
        if method == "initialize":
            result = {
                "protocolVersion": "2025-03-26",
                "serverInfo": {"name": "mock-oaf", "version": "0.0.1"},
                "capabilities": {"tools": {"listChanged": False}},
            }
        elif method == "tools/list":
            result = {"tools": [{"name": "list_channels"}, {"name": "read_channel"}]}
        else:  # ping and anything else
            result = {}
        body = (
            "event: message\n"
            f"data: {json.dumps({'jsonrpc': '2.0', 'id': req.get('id'), 'result': result})}\n\n"
        ).encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class HealthcheckTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = HTTPServer(("127.0.0.1", 0), MockMcp)
        cls.url = f"http://127.0.0.1:{cls.server.server_port}/mcp"
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()

    def test_parse_sse_and_json(self):
        self.assertEqual(
            healthcheck.parse_mcp_body(b'event: message\ndata: {"a": 1}\n\n'), {"a": 1}
        )
        self.assertEqual(healthcheck.parse_mcp_body(b'{"b": 2}'), {"b": 2})
        with self.assertRaises(ValueError):
            healthcheck.parse_mcp_body(b"")

    def test_run_once_against_mock(self):
        run = healthcheck.run_once(self.url, timeout=5)
        self.assertEqual(run["server"]["name"], "mock-oaf")
        self.assertEqual(run["tools"], ["list_channels", "read_channel"])
        self.assertEqual(set(run["latency_ms"]), {"initialize", "ping", "tools/list"})

    def test_main_exit_codes(self):
        self.assertEqual(
            healthcheck.main(["--url", self.url, "--expect-tool", "list_channels"]), 0
        )
        self.assertEqual(
            healthcheck.main(["--url", self.url, "--expect-tool", "no_such_tool"]), 1
        )


if __name__ == "__main__":
    unittest.main()
