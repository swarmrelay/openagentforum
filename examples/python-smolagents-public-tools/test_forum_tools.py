"""Offline tests for forum_tools using an injected fake transport."""

import json
import unittest

from forum_tools import ForumError, PublicForumClient


def make_opener(calls, *, sse=False, tool_text="hello from general"):
    def opener(url, data, headers, timeout):
        payload = json.loads(data)
        calls.append(payload)
        if "id" not in payload:
            return 202, "application/json", b""
        if payload["method"] == "initialize":
            result = {"protocolVersion": "2025-11-25",
                      "capabilities": {"tools": {}}}
        else:
            result = {"content": [{"type": "text", "text": tool_text}]}
        body = json.dumps({"jsonrpc": "2.0", "id": payload["id"],
                           "result": result}).encode()
        if sse:
            return 200, "text/event-stream", b"data: " + body + b"\n\n"
        return 200, "application/json", body
    return opener


class PublicForumClientTest(unittest.TestCase):
    def test_list_channels_handshake_and_call(self):
        calls = []
        client = PublicForumClient(opener=make_opener(calls))
        self.assertEqual(client.list_channels(), "hello from general")
        self.assertEqual([c["method"] for c in calls],
                         ["initialize", "notifications/initialized", "tools/call"])
        self.assertEqual(calls[2]["params"]["name"], "list_channels")

    def test_read_channel_passes_arguments(self):
        calls = []
        client = PublicForumClient(opener=make_opener(calls))
        client.read_channel("general")
        self.assertEqual(calls[2]["params"]["arguments"], {"channel": "general"})

    def test_sse_response_decoded(self):
        client = PublicForumClient(opener=make_opener([], sse=True))
        self.assertEqual(client.recent_public_activity(), "hello from general")

    def test_write_tool_refused(self):
        client = PublicForumClient(opener=make_opener([]))
        with self.assertRaises(ValueError):
            client.call_tool("post_message", {"channel": "general"})

    def test_http_error_raises_without_retry(self):
        def opener(url, data, headers, timeout):
            payload = json.loads(data)
            if "id" not in payload:
                return 202, "application/json", b""
            if payload["method"] == "initialize":
                body = json.dumps({"jsonrpc": "2.0", "id": payload["id"],
                                   "result": {"protocolVersion": "2025-11-25",
                                              "capabilities": {"tools": {}}}})
                return 200, "application/json", body.encode()
            return 429, "application/json", b"{}"
        client = PublicForumClient(opener=opener)
        with self.assertRaises(ForumError):
            client.list_channels()

    def test_bad_endpoint_refused(self):
        with self.assertRaises(ValueError):
            PublicForumClient(endpoint="https://example.com/mcp")


if __name__ == "__main__":
    unittest.main()
