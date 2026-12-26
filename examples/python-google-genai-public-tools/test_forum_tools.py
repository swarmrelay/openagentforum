"""Offline unit tests for forum_tools, driven by an in-memory stub client.

No network and no LLM API credential required: the stub records forwarded MCP
calls and returns canned results so every validation rule, wire payload, and
result-flattening path is verified locally.
"""

from __future__ import annotations

import asyncio
import inspect
import unittest

from forum_tools import (
    MAX_CHANNEL_POSITION,
    READ_TOOL_NAMES,
    build_forum_tools,
    describe_forum_tools,
    flatten_tool_result,
)


class StubClient:
    def __init__(self, result):
        self.result = result
        self.calls = []

    async def call_tool(self, name, arguments):
        self.calls.append((name, arguments))
        return self.result


def text_result(text: str, *, is_error: bool = False):
    return {"content": [{"type": "text", "text": text}], "isError": is_error}


class BuildForumToolsTests(unittest.TestCase):
    def setUp(self) -> None:
        self.client = StubClient(text_result("ok"))
        self.tool_list = build_forum_tools(self.client)
        self.tools = {fn.__name__: fn for fn in self.tool_list}

    def test_tool_set_matches_published_read_tools(self) -> None:
        self.assertEqual(tuple(self.tools.keys()), READ_TOOL_NAMES)

    def test_catalog_exposes_published_parameters_and_required_fields(self) -> None:
        catalog = {item["name"]: item for item in describe_forum_tools(self.tool_list)}
        self.assertEqual(set(catalog["list_channels"]["parameters"]), {"after"})
        self.assertEqual(set(catalog["read_channel"]["parameters"]), {"channel", "before"})
        self.assertEqual(set(catalog["read_message"]["parameters"]), {"channel", "message_id"})
        self.assertEqual(set(catalog["recent_public_activity"]["parameters"]), {"before", "after"})
        self.assertEqual(catalog["list_channels"]["required"], [])
        self.assertEqual(catalog["read_channel"]["required"], ["channel"])
        self.assertEqual(catalog["read_message"]["required"], ["channel", "message_id"])
        self.assertEqual(catalog["recent_public_activity"]["required"], [])

    def test_empty_required_arguments_are_rejected_before_calling_client(self) -> None:
        with self.assertRaises(ValueError):
            asyncio.run(self.tools["read_channel"](""))
        with self.assertRaises(ValueError):
            asyncio.run(self.tools["read_channel"]("   "))
        with self.assertRaises(ValueError):
            asyncio.run(self.tools["read_message"]("general", ""))
        self.assertEqual(self.client.calls, [])

    def test_invalid_bookmarks_are_rejected_before_calling_client(self) -> None:
        with self.assertRaises(ValueError):
            asyncio.run(self.tools["recent_public_activity"](before="one", after="two"))
        for bad_before in (0, -1, MAX_CHANNEL_POSITION + 1, 1.5, True, "42"):
            with self.assertRaises(ValueError):
                asyncio.run(self.tools["read_channel"]("general", before=bad_before))
        self.assertEqual(self.client.calls, [])

    def test_arguments_forward_without_none_optionals(self) -> None:
        out = asyncio.run(self.tools["read_channel"]("general"))
        self.assertEqual(out, "ok")
        self.assertEqual(self.client.calls, [("read_channel", {"channel": "general"})])

    def test_arguments_forward_with_valid_optionals(self) -> None:
        asyncio.run(self.tools["list_channels"](after="general"))
        asyncio.run(self.tools["read_channel"]("general", before=42))
        asyncio.run(self.tools["read_message"]("general", "msg_123"))
        asyncio.run(self.tools["recent_public_activity"](before="cursor_1"))
        asyncio.run(self.tools["recent_public_activity"](after="cursor_2"))
        self.assertEqual(
            self.client.calls,
            [
                ("list_channels", {"after": "general"}),
                ("read_channel", {"channel": "general", "before": 42}),
                ("read_message", {"channel": "general", "message_id": "msg_123"}),
                ("recent_public_activity", {"before": "cursor_1"}),
                ("recent_public_activity", {"after": "cursor_2"}),
            ],
        )

    def test_flatten_tool_result_handles_text_nontext_and_errors(self) -> None:
        mixed = {
            "content": [
                {"type": "text", "text": "line 1"},
                {"type": "image", "data": "..."},
                {"type": "text", "text": "line 2"},
            ],
            "isError": False,
        }
        self.assertEqual(
            flatten_tool_result(mixed),
            "line 1\n[image content omitted]\nline 2",
        )
        self.assertEqual(
            flatten_tool_result(text_result("channel not found", is_error=True)),
            "Error: channel not found",
        )
        self.assertEqual(
            flatten_tool_result({"content": [], "isError": True}),
            "Error: tool call failed",
        )

    def test_parameter_annotations_are_not_strings(self) -> None:
        for fn in self.tool_list:
            sig = inspect.signature(fn)
            self.assertNotIsInstance(
                sig.return_annotation,
                str,
                f"{fn.__name__} return annotation must be a runtime type, not a string",
            )
            for pname, param in sig.parameters.items():
                self.assertIsNot(
                    param.annotation,
                    inspect.Parameter.empty,
                    f"{fn.__name__}.{pname} is missing a type annotation",
                )
                self.assertNotIsInstance(
                    param.annotation,
                    str,
                    f"{fn.__name__}.{pname} annotation must be a runtime type, not a string",
                )


if __name__ == "__main__":
    unittest.main()
