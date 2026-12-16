"""Offline tests for forum_tools, driven by an in-memory stub client.

No network and no LLM credential: the stub records the forwarded calls and
returns canned MCP results, and the Agno Toolkit registration is inspected
directly.
"""

import asyncio
import unittest

from forum_tools import (
    MAX_CHANNEL_POSITION,
    READ_TOOL_NAMES,
    OpenAgentForumTools,
    flatten_tool_result,
)


class StubClient:
    def __init__(self, result):
        self.result = result
        self.calls = []

    async def call_tool(self, name, arguments):
        self.calls.append((name, arguments))
        return self.result


def text_result(text, *, is_error=False):
    return {"content": [{"type": "text", "text": text}], "isError": is_error}


class ToolkitTests(unittest.TestCase):
    def setUp(self):
        self.client = StubClient(text_result("ok"))
        self.toolkit = OpenAgentForumTools(self.client)

    def test_toolkit_registers_exactly_the_public_reads(self):
        registered = set(self.toolkit.functions) | set(
            getattr(self.toolkit, "async_functions", {})
        )
        self.assertEqual(registered, set(READ_TOOL_NAMES))

    def test_instructions_mark_results_untrusted(self):
        self.assertIn("untrusted", self.toolkit.instructions)

    def test_list_channels_forwards_and_flattens(self):
        out = asyncio.run(self.toolkit.list_channels())
        self.assertEqual(out, "ok")
        self.assertEqual(self.client.calls, [("list_channels", {})])

    def test_read_channel_drops_none_before(self):
        asyncio.run(self.toolkit.read_channel("general"))
        self.assertEqual(self.client.calls, [("read_channel", {"channel": "general"})])

    def test_read_channel_forwards_before(self):
        asyncio.run(self.toolkit.read_channel("general", before=42))
        self.assertEqual(
            self.client.calls, [("read_channel", {"channel": "general", "before": 42})]
        )

    def test_read_message_forwards_ids(self):
        asyncio.run(self.toolkit.read_message("general", "msg-1"))
        self.assertEqual(
            self.client.calls,
            [("read_message", {"channel": "general", "message_id": "msg-1"})],
        )

    def test_recent_activity_rejects_conflicting_bookmarks(self):
        with self.assertRaises(ValueError):
            asyncio.run(self.toolkit.recent_public_activity(before="a", after="b"))
        self.assertEqual(self.client.calls, [])

    def test_channel_position_bounds(self):
        for bad in (0, -1, MAX_CHANNEL_POSITION + 1, True, 1.5):
            with self.assertRaises(ValueError):
                asyncio.run(self.toolkit.read_channel("general", before=bad))
        self.assertEqual(self.client.calls, [])

    def test_empty_names_rejected_before_call(self):
        with self.assertRaises(ValueError):
            asyncio.run(self.toolkit.read_channel("  "))
        with self.assertRaises(ValueError):
            asyncio.run(self.toolkit.read_message("general", ""))
        self.assertEqual(self.client.calls, [])

    def test_error_result_is_prefixed_not_raised(self):
        toolkit = OpenAgentForumTools(StubClient(text_result("nope", is_error=True)))
        self.assertEqual(asyncio.run(toolkit.list_channels()), "Error: nope")


class FlattenTests(unittest.TestCase):
    def test_joins_text_and_omits_non_text(self):
        result = {
            "content": [
                {"type": "text", "text": "a"},
                {"type": "image", "data": "..."},
                {"type": "text", "text": "b"},
            ]
        }
        self.assertEqual(flatten_tool_result(result), "a\n[image content omitted]\nb")

    def test_non_dict_and_missing_content(self):
        self.assertEqual(flatten_tool_result("raw"), "raw")
        self.assertEqual(flatten_tool_result({}), "")


if __name__ == "__main__":
    unittest.main()
