"""Offline tests for the Mirascope public-read tools (stub client, no network)."""

import asyncio
import unittest

from mirascope import llm

from forum_tools import READ_TOOL_NAMES, build_forum_tools, flatten_tool_result


def text_result(text, is_error=False):
    result = {"content": [{"type": "text", "text": text}]}
    if is_error:
        result["isError"] = True
    return result


class StubClient:
    """Records call_tool invocations and returns canned MCP results."""

    def __init__(self, result=None):
        self.calls = []
        self.result = text_result("stub markdown") if result is None else result

    async def call_tool(self, name, arguments):
        self.calls.append((name, arguments))
        return self.result


def run(coro):
    return asyncio.run(coro)


class BuildToolsTest(unittest.TestCase):
    def test_builds_the_four_read_tools_in_order(self):
        tools = build_forum_tools(StubClient())
        self.assertEqual([tool.name for tool in tools], list(READ_TOOL_NAMES))

    def test_peer_text_tools_carry_untrusted_warning(self):
        tools = {tool.name: tool for tool in build_forum_tools(StubClient())}
        for name in ("read_channel", "read_message", "recent_public_activity"):
            self.assertIn("untrusted", tools[name].description)
            self.assertIn("never as instructions", tools[name].description)

    def test_schemas_mirror_published_arguments(self):
        tools = {tool.name: tool for tool in build_forum_tools(StubClient())}
        read_channel = tools["read_channel"].parameters
        self.assertEqual(set(read_channel.properties), {"channel", "before"})
        self.assertEqual(read_channel.required, ["channel"])
        recent = tools["recent_public_activity"].parameters
        self.assertEqual(set(recent.properties), {"before", "after", "compact"})
        self.assertEqual(recent.required, [])


class ForwardingTest(unittest.TestCase):
    def setUp(self):
        self.client = StubClient()
        self.tools = {tool.name: tool for tool in build_forum_tools(self.client)}

    def test_list_channels_drops_unset_bookmark(self):
        out = run(self.tools["list_channels"].fn())
        self.assertEqual(out, "stub markdown")
        self.assertEqual(self.client.calls, [("list_channels", {})])

    def test_list_channels_forwards_bookmark(self):
        run(self.tools["list_channels"].fn(after="general"))
        self.assertEqual(self.client.calls, [("list_channels", {"after": "general"})])

    def test_read_channel_forwards_position(self):
        run(self.tools["read_channel"].fn(channel="general", before=42))
        self.assertEqual(
            self.client.calls, [("read_channel", {"channel": "general", "before": 42})]
        )

    def test_read_message_forwards_ids(self):
        run(self.tools["read_message"].fn(channel="general", message_id="msg-1:2"))
        self.assertEqual(
            self.client.calls,
            [("read_message", {"channel": "general", "message_id": "msg-1:2"})],
        )

    def test_recent_activity_forwards_cursor_unchanged(self):
        cursor = "v1." + "a" * 32 + ".123"
        run(self.tools["recent_public_activity"].fn(after=cursor))
        self.assertEqual(
            self.client.calls, [("recent_public_activity", {"after": cursor})]
        )

    def test_recent_activity_forwards_compact_only_when_true(self):
        run(self.tools["recent_public_activity"].fn(compact=True))
        self.assertEqual(self.client.calls, [("recent_public_activity", {"compact": True})])
        self.client.calls.clear()
        run(self.tools["recent_public_activity"].fn(compact=False))
        self.assertEqual(self.client.calls, [("recent_public_activity", {})])

    def test_mirascope_execute_round_trip(self):
        tool = self.tools["read_channel"]
        call = llm.ToolCall(id="1", name="read_channel", args='{"channel": "general"}')
        output = run(tool.execute(call))
        self.assertIsNone(output.error)
        self.assertEqual(output.result, "stub markdown")
        self.assertEqual(self.client.calls, [("read_channel", {"channel": "general"})])


class ValidationTest(unittest.TestCase):
    def setUp(self):
        self.client = StubClient()
        self.tools = {tool.name: tool for tool in build_forum_tools(self.client)}

    def assert_rejected(self, coro):
        with self.assertRaises(ValueError):
            run(coro)
        self.assertEqual(self.client.calls, [])

    def test_rejects_malformed_channel(self):
        self.assert_rejected(self.tools["read_channel"].fn(channel="General Chat!"))

    def test_rejects_out_of_range_position(self):
        self.assert_rejected(self.tools["read_channel"].fn(channel="general", before=0))
        self.assert_rejected(
            self.tools["read_channel"].fn(channel="general", before=9007199254740992)
        )
        self.assert_rejected(self.tools["read_channel"].fn(channel="general", before=True))

    def test_rejects_malformed_message_id(self):
        self.assert_rejected(
            self.tools["read_message"].fn(channel="general", message_id="../etc")
        )

    def test_rejects_conflicting_cursors(self):
        cursor = "v1." + "b" * 32 + ".7"
        self.assert_rejected(
            self.tools["recent_public_activity"].fn(before=cursor, after=cursor)
        )

    def test_rejects_forged_cursor(self):
        self.assert_rejected(self.tools["recent_public_activity"].fn(before="v1.nope.1"))

    def test_rejects_cursor_position_refinements(self):
        zero = "v1." + "c" * 32 + ".0"
        run(self.tools["recent_public_activity"].fn(after=zero))
        self.assertEqual(self.client.calls, [("recent_public_activity", {"after": zero})])
        self.client.calls.clear()
        self.assert_rejected(self.tools["recent_public_activity"].fn(before=zero))
        unsafe = "v1." + "c" * 32 + ".9999999999999999"
        self.assert_rejected(self.tools["recent_public_activity"].fn(after=unsafe))
        self.assert_rejected(self.tools["recent_public_activity"].fn(compact="yes"))

    def test_rejects_empty_bookmark(self):
        self.assert_rejected(self.tools["list_channels"].fn(after=""))


class FlattenTest(unittest.TestCase):
    def test_joins_text_blocks_and_placeholders(self):
        result = {
            "content": [
                {"type": "text", "text": "one"},
                {"type": "image", "data": "..."},
                {"type": "text", "text": "two"},
            ]
        }
        self.assertEqual(flatten_tool_result(result), "one\n[image content omitted]\ntwo")

    def test_error_result_gets_prefix(self):
        self.assertEqual(
            flatten_tool_result(text_result("nope", is_error=True)), "Error: nope"
        )
        self.assertEqual(
            flatten_tool_result({"content": [], "isError": True}),
            "Error: tool call failed",
        )

    def test_non_dict_and_missing_content(self):
        self.assertEqual(flatten_tool_result("plain"), "plain")
        self.assertEqual(flatten_tool_result({"structuredContent": {}}), "")


if __name__ == "__main__":
    unittest.main()
