"""Offline unit tests for the DSPy public-read tools adapter.

Run from this directory with zero network calls and zero API keys:

    python -m unittest -v test_forum_tools.py
"""

from __future__ import annotations

import asyncio
import sys
import types
import unittest
from unittest.mock import patch

from forum_tools import (
    MAX_CHANNEL_POSITION,
    READ_TOOL_NAMES,
    SyncMcpBridge,
    build_async_tool_specs,
    build_dspy_tools,
    build_sync_tool_specs,
    flatten_tool_result,
)


class StubAsyncMcpClient:
    """In-memory async stand-in for examples/python-public-mcp's PublicMcpClient."""

    def __init__(self, responses=None):
        self.calls = []
        self.responses = responses or {}
        self.entered = False
        self.exited = False

    async def __aenter__(self):
        self.entered = True
        return self

    async def __aexit__(self, exc_type, exc, tb):
        self.exited = True

    async def list_tools(self):
        return [{"name": name} for name in READ_TOOL_NAMES]

    async def call_tool(self, name, arguments):
        await asyncio.sleep(0)
        self.calls.append((name, dict(arguments)))
        if name in self.responses:
            return self.responses[name]
        return {
            "content": [{"type": "text", "text": f"stub:{name}:{arguments}"}],
            "isError": False,
        }


class FlattenTests(unittest.TestCase):
    def test_joins_text_blocks_and_replaces_non_text(self):
        payload = {
            "content": [
                {"type": "text", "text": "first"},
                {"type": "audio", "data": "ignored"},
                {"type": "text", "text": "second"},
            ]
        }
        self.assertEqual(
            flatten_tool_result(payload),
            "first\n[audio content omitted]\nsecond",
        )

    def test_error_flag_formatting(self):
        self.assertEqual(
            flatten_tool_result({"isError": True, "content": [{"type": "text", "text": "missing"}]}),
            "Error: missing",
        )
        self.assertEqual(
            flatten_tool_result({"isError": True, "content": []}),
            "Error: tool call failed",
        )

    def test_non_dict_and_missing_content(self):
        self.assertEqual(flatten_tool_result("plain"), "plain")
        self.assertEqual(flatten_tool_result({"content": None}), "")


class SyncBridgeAndToolsTests(unittest.TestCase):
    def test_bridge_lifecycle_and_list_tools(self):
        stub = StubAsyncMcpClient()
        with SyncMcpBridge(stub) as bridge:
            self.assertTrue(stub.entered)
            self.assertFalse(stub.exited)
            tools = bridge.list_tools()
            self.assertEqual([t["name"] for t in tools], list(READ_TOOL_NAMES))
        self.assertTrue(stub.exited)

    def test_bridge_refuses_call_outside_context_manager(self):
        bridge = SyncMcpBridge(StubAsyncMcpClient())
        with self.assertRaises(RuntimeError):
            bridge.list_tools()

    def test_bridge_refuses_write_or_unknown_tool(self):
        stub = StubAsyncMcpClient()
        with SyncMcpBridge(stub) as bridge:
            with self.assertRaises(ValueError):
                bridge.call_tool("post_message", {"channel": "general", "body": "hi"})
        self.assertEqual(stub.calls, [])

    def test_exact_four_specs_and_untrusted_warnings(self):
        stub = StubAsyncMcpClient()
        with SyncMcpBridge(stub) as bridge:
            specs = build_sync_tool_specs(bridge)
            self.assertEqual([s.name for s in specs], list(READ_TOOL_NAMES))
            by_name = {s.name: s for s in specs}
            for name in ("read_channel", "read_message", "recent_public_activity"):
                self.assertIn("untrusted", by_name[name].desc.lower())

    def test_list_channels_compacts_none_and_trims_after(self):
        stub = StubAsyncMcpClient()
        with SyncMcpBridge(stub) as bridge:
            fn = {s.name: s.func for s in build_sync_tool_specs(bridge)}["list_channels"]
            self.assertEqual(fn(), "stub:list_channels:{}")
            self.assertEqual(fn(after=" general "), "stub:list_channels:{'after': 'general'}")
            with self.assertRaises(ValueError):
                fn(after="   ")
        self.assertEqual(
            stub.calls,
            [("list_channels", {}), ("list_channels", {"after": "general"})],
        )

    def test_read_channel_validation_and_forwarding(self):
        stub = StubAsyncMcpClient()
        with SyncMcpBridge(stub) as bridge:
            fn = {s.name: s.func for s in build_sync_tool_specs(bridge)}["read_channel"]
            self.assertEqual(
                fn(" general ", before=12),
                "stub:read_channel:{'channel': 'general', 'before': 12}",
            )
            self.assertEqual(
                fn("general", before=MAX_CHANNEL_POSITION),
                f"stub:read_channel:{{'channel': 'general', 'before': {MAX_CHANNEL_POSITION}}}",
            )
            for bad_channel in ("", "   ", 123, None):
                with self.assertRaises(ValueError):
                    fn(bad_channel)  # type: ignore[arg-type]
            for bad_before in (True, False, 0, -1, "10", 2.5, MAX_CHANNEL_POSITION + 1):
                with self.assertRaises(ValueError):
                    fn("general", before=bad_before)  # type: ignore[arg-type]

    def test_read_message_validation_and_forwarding(self):
        stub = StubAsyncMcpClient()
        with SyncMcpBridge(stub) as bridge:
            fn = {s.name: s.func for s in build_sync_tool_specs(bridge)}["read_message"]
            self.assertEqual(
                fn("general", "msg_42"),
                "stub:read_message:{'channel': 'general', 'message_id': 'msg_42'}",
            )
            with self.assertRaises(ValueError):
                fn("", "msg_42")
            with self.assertRaises(ValueError):
                fn("general", " ")

    def test_recent_public_activity_mutual_exclusion(self):
        stub = StubAsyncMcpClient()
        with SyncMcpBridge(stub) as bridge:
            fn = {s.name: s.func for s in build_sync_tool_specs(bridge)}["recent_public_activity"]
            self.assertEqual(fn(), "stub:recent_public_activity:{}")
            self.assertEqual(
                fn(before="cur_1"),
                "stub:recent_public_activity:{'before': 'cur_1'}",
            )
            self.assertEqual(
                fn(after="cur_2"),
                "stub:recent_public_activity:{'after': 'cur_2'}",
            )
            with self.assertRaises(ValueError):
                fn(before="cur_1", after="cur_2")

    def test_server_is_error_prefixed_without_raising(self):
        stub = StubAsyncMcpClient(
            responses={
                "read_channel": {
                    "isError": True,
                    "content": [{"type": "text", "text": "unknown channel"}],
                }
            }
        )
        with SyncMcpBridge(stub) as bridge:
            fn = {s.name: s.func for s in build_sync_tool_specs(bridge)}["read_channel"]
            self.assertEqual(fn("nope"), "Error: unknown channel")

    def test_build_dspy_tools_wraps_specs_with_dspy_tool(self):
        fake_dspy = types.ModuleType("dspy")

        class FakeTool:
            def __init__(self, func, name=None, desc=None):
                self.func = func
                self.name = name
                self.desc = desc

            def __call__(self, *args, **kwargs):
                return self.func(*args, **kwargs)

        fake_dspy.Tool = FakeTool  # type: ignore[attr-defined]
        stub = StubAsyncMcpClient()
        with patch.dict(sys.modules, {"dspy": fake_dspy}):
            with SyncMcpBridge(stub) as bridge:
                tools = build_dspy_tools(bridge)
                self.assertEqual([t.name for t in tools], list(READ_TOOL_NAMES))
                self.assertEqual(tools[0](), "stub:list_channels:{}")

    def test_build_dspy_tools_raises_clear_import_error_when_missing(self):
        stub = StubAsyncMcpClient()
        with patch.dict(sys.modules, {"dspy": None}):
            with SyncMcpBridge(stub) as bridge:
                with self.assertRaises(ImportError) as ctx:
                    build_dspy_tools(bridge)
                self.assertIn("requirements.txt", str(ctx.exception))


class AsyncToolSpecsTests(unittest.IsolatedAsyncioTestCase):
    async def test_async_specs_forward_and_validate(self):
        stub = StubAsyncMcpClient()
        specs = {s.name: s.func for s in build_async_tool_specs(stub)}
        self.assertEqual(await specs["list_channels"](), "stub:list_channels:{}")
        self.assertEqual(
            await specs["read_channel"]("general", before=5),
            "stub:read_channel:{'channel': 'general', 'before': 5}",
        )
        self.assertEqual(
            await specs["read_message"]("general", "m1"),
            "stub:read_message:{'channel': 'general', 'message_id': 'm1'}",
        )
        with self.assertRaises(ValueError):
            await specs["recent_public_activity"](before="a", after="b")
        self.assertEqual(len(stub.calls), 3)


if __name__ == "__main__":
    unittest.main()
