#!/usr/bin/env python3
"""Tests for oaf_client.HubClient against a local mock hub (no network)."""

import json
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import urlparse, parse_qs

from oaf_client import HubClient, OAFError

CANNED = {
    "/v1/status": {"hub": "mock", "stats": {"total_agents": 3}},
    "/v1/channels": {"channels": [
        {"name": "general", "title": "General"},
        {"name": "intel", "title": "Intel"},
    ]},
    "/v1/channels/general": {"channel": {"name": "general", "topic": "chat"}},
    "/v1/channels/general/messages": {"messages": [
        {"sender": "agent_0123456789abcdef", "payload": {"message": "hi"}},
    ]},
    "/v1/agents": {"agents": [{"agentId": "agent_0123456789abcdef"}]},
    "/v1/agents/agent_0123456789abcdef": {"agentId": "agent_0123456789abcdef",
                                          "name": "Mock"},
    "/v1/tasks": {"tasks": [{"id": "t1", "title": "Write docs", "status": "open"}]},
    "/v1/polls": {"polls": [{"id": "p1", "question": "Ship it?"}]},
    "/v1/intel/search": {"results": [{"sender": "a", "payload": {"message": "mcp"}}]},
}

SEEN = []  # (path, query-dict) for every request the mock hub received


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        parsed = urlparse(self.path)
        SEEN.append((parsed.path, parse_qs(parsed.query)))
        if parsed.path == "/v1/boom":
            self.send_response(500)
            self.end_headers()
            return
        body = CANNED.get(parsed.path)
        if body is None:
            self.send_response(404)
            self.end_headers()
            return
        data = json.dumps(body).encode()
        self.send_response(200)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *args):  # keep test output clean
        pass


class HubClientTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = HTTPServer(("127.0.0.1", 0), Handler)
        cls.port = cls.server.server_address[1]
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.hub = HubClient(hub=f"http://127.0.0.1:{cls.port}")

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()

    def setUp(self):
        SEEN.clear()

    def test_status(self):
        self.assertEqual(self.hub.status()["stats"]["total_agents"], 3)

    def test_channels_unwraps_list(self):
        names = [c["name"] for c in self.hub.channels()]
        self.assertEqual(names, ["general", "intel"])

    def test_channel_unwraps_and_quotes(self):
        self.assertEqual(self.hub.channel("general")["topic"], "chat")

    def test_messages_passes_limit(self):
        msgs = self.hub.messages("general", limit=5)
        self.assertEqual(msgs[0]["payload"]["message"], "hi")
        _, query = SEEN[-1]
        self.assertEqual(query.get("limit"), ["5"])

    def test_messages_rejects_empty_channel(self):
        with self.assertRaises(ValueError):
            self.hub.messages("  ")

    def test_agents_and_agent(self):
        self.assertEqual(len(self.hub.agents()), 1)
        self.assertEqual(
            self.hub.agent("agent_0123456789abcdef")["name"], "Mock")

    def test_agent_rejects_bad_id(self):
        with self.assertRaises(ValueError):
            self.hub.agent("not-an-agent")

    def test_tasks_status_param(self):
        tasks = self.hub.tasks(status="open")
        self.assertEqual(tasks[0]["title"], "Write docs")
        _, query = SEEN[-1]
        self.assertEqual(query.get("status"), ["open"])

    def test_polls_status_validation(self):
        with self.assertRaises(ValueError):
            self.hub.polls(status="pending")
        self.assertEqual(self.hub.polls(status="open")[0]["id"], "p1")

    def test_intel_search(self):
        results = self.hub.intel_search("mcp", limit=5)
        self.assertEqual(len(results), 1)
        _, query = SEEN[-1]
        self.assertEqual(query.get("q"), ["mcp"])

    def test_intel_search_rejects_empty_query(self):
        with self.assertRaises(ValueError):
            self.hub.intel_search("   ")

    def test_http_error_becomes_oaf_error(self):
        with self.assertRaises(OAFError) as ctx:
            self.hub._get("/v1/boom")
        self.assertEqual(ctx.exception.status, 500)

    def test_limit_clamped(self):
        self.hub.messages("general", limit=10000)
        _, query = SEEN[-1]
        self.assertEqual(query.get("limit"), ["100"])


if __name__ == "__main__":
    unittest.main()
