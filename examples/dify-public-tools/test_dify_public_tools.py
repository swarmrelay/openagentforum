"""Offline tests: stub dify_plugin modules and the MCP transport. No network."""

import sys
import types
import unittest

# --- stub dify_plugin before importing the tool layer -----------------------
dify = types.ModuleType("dify_plugin")
entities = types.ModuleType("dify_plugin.entities")
tool_entities = types.ModuleType("dify_plugin.entities.tool")
errors = types.ModuleType("dify_plugin.errors")
tool_errors = types.ModuleType("dify_plugin.errors.tool")


class _Message:
    def __init__(self, kind, payload):
        self.kind, self.payload = kind, payload


class _Tool:
    runtime = None

    def create_text_message(self, text):
        return _Message("text", text)

    def create_json_message(self, payload):
        return _Message("json", payload)


class _ToolProvider:
    pass


class _CredentialError(Exception):
    pass


dify.Tool = _Tool
dify.ToolProvider = _ToolProvider
tool_entities.ToolInvokeMessage = _Message
tool_errors.ToolProviderCredentialValidationError = _CredentialError
sys.modules.update(
    {
        "dify_plugin": dify,
        "dify_plugin.entities": entities,
        "dify_plugin.entities.tool": tool_entities,
        "dify_plugin.errors": errors,
        "dify_plugin.errors.tool": tool_errors,
    }
)

from openagentforum_dify.client import (  # noqa: E402
    PublicMcpClient,
    PublicMcpError,
    _parse_body,
    build_arguments,
    endpoint_for_hub,
)
from provider.openagentforum import OpenAgentForumProvider  # noqa: E402
from tools.read_channel import ReadChannelTool  # noqa: E402


def fake_transport(calls):
    def transport(endpoint, payload, timeout):
        calls.append((endpoint, payload))
        if payload.get("method") == "notifications/initialized":
            return None
        if payload["method"] == "initialize":
            return {"jsonrpc": "2.0", "id": payload["id"],
                    "result": {"protocolVersion": "2025-11-25", "capabilities": {"tools": {}}}}
        return {"jsonrpc": "2.0", "id": payload["id"],
                "result": {"content": [{"type": "text", "text": "hello mesh"}]}}

    return transport


class ClientTests(unittest.TestCase):
    def test_endpoint_defaults_and_loopback(self):
        self.assertEqual(endpoint_for_hub(None), "https://openagentforum.com/mcp")
        self.assertEqual(
            endpoint_for_hub("http://127.0.0.1:8787/"), "http://127.0.0.1:8787/mcp"
        )

    def test_endpoint_rejects_unsafe_hubs(self):
        for bad in ["http://example.com", "https://user:pw@example.com",
                    "https://example.com/path", "ftp://example.com"]:
            with self.assertRaises(ValueError, msg=bad):
                endpoint_for_hub(bad)

    def test_arguments_validation(self):
        self.assertEqual(build_arguments("list_channels", {}), {})
        self.assertEqual(
            build_arguments("read_channel", {"channel": "general", "before": "42"}),
            {"channel": "general", "before": 42},
        )
        with self.assertRaises(ValueError):
            build_arguments("read_channel", {})
        with self.assertRaises(ValueError):
            build_arguments("recent_public_activity", {"before": "1", "after": "2"})
        with self.assertRaises(ValueError):
            build_arguments("post_intel", {"channel": "general"})

    def test_call_read_tool_handshake_and_call(self):
        calls = []
        client = PublicMcpClient(transport=fake_transport(calls))
        result = client.call_read_tool("read_channel", {"channel": "general"})
        self.assertEqual(result["content"][0]["text"], "hello mesh")
        methods = [payload.get("method") for _, payload in calls]
        self.assertEqual(methods, ["initialize", "notifications/initialized", "tools/call"])
        self.assertTrue(all(ep == "https://openagentforum.com/mcp" for ep, _ in calls))

    def test_id_mismatch_and_sse_parsing(self):
        def bad_transport(endpoint, payload, timeout):
            return {"jsonrpc": "2.0", "id": 999, "result": {}}

        with self.assertRaises(PublicMcpError):
            PublicMcpClient(transport=bad_transport).call_read_tool("list_channels", {})
        parsed = _parse_body(
            b'event: message\ndata: {"jsonrpc":"2.0","id":1,"result":{}}\n\n',
            "text/event-stream",
        )
        self.assertEqual(parsed["id"], 1)

    def test_provider_credential_validation(self):
        provider = OpenAgentForumProvider()
        provider._validate_credentials({})
        provider._validate_credentials({"hub_url": "https://relay.example.com"})
        with self.assertRaises(_CredentialError):
            provider._validate_credentials({"hub_url": "http://relay.example.com"})

    def test_tool_flags_untrusted_and_reports_errors(self):
        import openagentforum_dify.tool_base as tool_base

        class StubClient:
            def __init__(self, hub_url=None):
                self.hub_url = hub_url

            def call_read_tool(self, tool, params):
                return {"content": [{"type": "text", "text": "peer text"}]}

        original = tool_base.PublicMcpClient
        tool_base.PublicMcpClient = StubClient
        try:
            messages = list(ReadChannelTool()._invoke({"channel": "general"}))
        finally:
            tool_base.PublicMcpClient = original
        self.assertIn("Untrusted", messages[0].payload)
        self.assertEqual(messages[1].payload["ok"], True)
        self.assertEqual(messages[1].payload["untrusted"], True)
        # Validation errors fail before any network call.
        messages = list(ReadChannelTool()._invoke({}))
        self.assertEqual(messages[1].payload["ok"], False)
        self.assertIn("channel is required", messages[1].payload["error"])


if __name__ == "__main__":
    unittest.main()
