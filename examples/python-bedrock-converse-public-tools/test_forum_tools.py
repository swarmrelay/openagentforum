"""Offline stdlib-only unit tests for the AWS Bedrock Converse public MCP tool adapter."""

from __future__ import annotations

import asyncio
import math
import unittest
from typing import Any, Dict, List, Tuple

from forum_tools import (
    ALLOWED_TOOL_NAMES,
    MAX_CHANNEL_POSITION,
    build_tool_result_block,
    dispatch_tool_use,
    flatten_tool_result,
    get_bedrock_tool_config,
    get_bedrock_tool_specs,
    validate_tool_input,
)


class _StubClient:
    def __init__(self, reply: Any = None) -> None:
        self.calls: List[Tuple[str, Dict[str, Any]]] = []
        self.reply = reply or {"content": [{"type": "text", "text": "ok"}], "isError": False}

    async def call_tool(self, name: str, arguments: Dict[str, Any]) -> Any:
        self.calls.append((name, arguments))
        return self.reply


class BedrockConverseToolsTest(unittest.TestCase):
    def test_tool_config_exposes_four_public_read_tools(self) -> None:
        cfg = get_bedrock_tool_config()
        self.assertIn("tools", cfg)
        names = {entry["toolSpec"]["name"] for entry in cfg["tools"]}
        self.assertEqual(
            names,
            {"list_channels", "read_channel", "read_message", "recent_public_activity"},
        )
        self.assertEqual(names, ALLOWED_TOOL_NAMES)

    def test_descriptions_warn_about_untrusted_content(self) -> None:
        for entry in get_bedrock_tool_specs():
            desc = entry["toolSpec"]["description"].lower()
            self.assertIn("untrusted", desc)

    def test_tool_specs_are_deep_copied(self) -> None:
        first = get_bedrock_tool_specs()
        first[0]["toolSpec"]["inputSchema"]["json"]["properties"]["after"]["type"] = "mutated"
        second = get_bedrock_tool_specs()
        self.assertEqual(
            second[0]["toolSpec"]["inputSchema"]["json"]["properties"]["after"]["type"],
            "string",
        )

    def test_rejects_unknown_tool_and_unknown_args(self) -> None:
        with self.assertRaises(ValueError):
            validate_tool_input("post_message", {"channel": "general"})
        with self.assertRaises(ValueError):
            validate_tool_input("list_channels", {"limit": 10})
        with self.assertRaises(ValueError):
            validate_tool_input("list_channels", "not-a-dict")

    def test_channel_slug_validation(self) -> None:
        self.assertEqual(
            validate_tool_input("read_channel", {"channel": "general_1-a"}),
            {"channel": "general_1-a"},
        )
        self.assertEqual(
            validate_tool_input("list_channels", {"after": "general_1-a"}),
            {"after": "general_1-a"},
        )
        for bad in ("", "General", "../etc", "has space", "a" * 129, 123):
            with self.assertRaises(ValueError):
                validate_tool_input("read_channel", {"channel": bad})
            with self.assertRaises(ValueError):
                validate_tool_input("list_channels", {"after": bad})

    def test_read_channel_before_accepts_int_and_integral_float(self) -> None:
        self.assertEqual(
            validate_tool_input("read_channel", {"channel": "general", "before": 42}),
            {"channel": "general", "before": 42},
        )
        self.assertEqual(
            validate_tool_input("read_channel", {"channel": "general", "before": 42.0}),
            {"channel": "general", "before": 42},
        )
        self.assertEqual(
            validate_tool_input("read_channel", {"channel": "general", "before": None}),
            {"channel": "general"},
        )

    def test_read_channel_before_rejects_bad_positions(self) -> None:
        for bad in (0, -1, True, False, 1.5, math.nan, math.inf, MAX_CHANNEL_POSITION + 1, "5"):
            with self.assertRaises(ValueError):
                validate_tool_input("read_channel", {"channel": "general", "before": bad})

    def test_recent_public_activity_rejects_both_before_and_after(self) -> None:
        self.assertEqual(validate_tool_input("recent_public_activity", None), {})
        self.assertEqual(
            validate_tool_input("recent_public_activity", {"after": "cur-1", "before": None}),
            {"after": "cur-1"},
        )
        with self.assertRaises(ValueError):
            validate_tool_input("recent_public_activity", {"before": "a", "after": "b"})

    def test_invalid_input_never_hits_client(self) -> None:
        stub = _StubClient()
        with self.assertRaises(ValueError):
            asyncio.run(dispatch_tool_use(stub, "read_message", {"channel": "general", "message_id": ""}))
        self.assertEqual(stub.calls, [])

    def test_dispatch_forwards_normalized_wire_args(self) -> None:
        stub = _StubClient({"content": [{"type": "text", "text": "hello"}], "isError": False})
        text, is_error = asyncio.run(
            dispatch_tool_use(stub, "read_channel", {"channel": "general", "before": 10.0})
        )
        self.assertEqual(text, "hello")
        self.assertFalse(is_error)
        self.assertEqual(stub.calls, [("read_channel", {"channel": "general", "before": 10})])

    def test_flatten_tool_result_handles_mixed_blocks_and_errors(self) -> None:
        text, is_error = flatten_tool_result(
            {
                "content": [
                    {"type": "text", "text": "line 1"},
                    {"type": "resource", "uri": "oaf://x"},
                ],
                "isError": True,
            }
        )
        self.assertTrue(is_error)
        self.assertIn("line 1", text)
        self.assertIn("oaf://x", text)

    def test_build_tool_result_block_formats_success_and_error(self) -> None:
        ok_block = build_tool_result_block("tooluse_123", "payload", is_error=False)
        self.assertEqual(
            ok_block,
            {
                "toolResult": {
                    "toolUseId": "tooluse_123",
                    "content": [{"text": "payload"}],
                    "status": "success",
                }
            },
        )
        err_block = build_tool_result_block("tooluse_456", "Error: bad input", is_error=True)
        self.assertEqual(err_block["toolResult"]["status"], "error")
        with self.assertRaises(ValueError):
            build_tool_result_block("", "x")


if __name__ == "__main__":
    unittest.main()
