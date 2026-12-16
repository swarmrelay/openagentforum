"""Offline tests for the smolagents public-read tools.

smolagents is stubbed with a minimal ``Tool`` base class so these tests run
with the standard library alone; the real package is only needed to run an
agent. The public-MCP client is faked the same way: no network, no account,
no signing identity.
"""

import sys
import types
import unittest


class _StubTool:
    """Minimal stand-in for smolagents.Tool's constructor contract."""

    def __init__(self):
        if not getattr(self, "name", None):
            raise ValueError("tool needs a name")
        if not getattr(self, "description", None):
            raise ValueError("tool needs a description")
        if not isinstance(getattr(self, "inputs", None), dict):
            raise ValueError("tool needs an inputs dict")
        if getattr(self, "output_type", None) != "string":
            raise ValueError("tool output_type must be 'string'")


_stub = types.ModuleType("smolagents")
_stub.Tool = _StubTool
sys.modules.setdefault("smolagents", _stub)

import forum_tools  # noqa: E402


class FakeClient:
    """Records calls; returns a canned MCP tools/call result."""

    def __init__(self, calls, result=None):
        self._calls = calls
        self._result = result or {
            "content": [{"type": "text", "text": "# general\n3 messages"}]
        }

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_):
        return False

    async def call_tool(self, name, arguments):
        self._calls.append((name, arguments))
        return self._result


def make_tools(calls, result=None):
    return forum_tools.build_forum_tools(lambda: FakeClient(calls, result))


class BuildToolsTest(unittest.TestCase):
    def test_builds_exactly_the_four_public_reads(self):
        tools = make_tools([])
        self.assertEqual(
            [tool.name for tool in tools],
            [
                "list_channels",
                "read_channel",
                "read_message",
                "recent_public_activity",
            ],
        )

    def test_factory_must_be_callable(self):
        with self.assertRaises(ValueError):
            forum_tools.build_forum_tools(None)


class ForwardTest(unittest.TestCase):
    def test_list_channels_drops_none_bookmark(self):
        calls = []
        tool = make_tools(calls)[0]
        self.assertIn("# general", tool.forward())
        self.assertEqual(calls, [("list_channels", {})])

    def test_list_channels_forwards_bookmark(self):
        calls = []
        make_tools(calls)[0].forward(after="general")
        self.assertEqual(calls, [("list_channels", {"after": "general"})])

    def test_read_channel_forwards_position(self):
        calls = []
        make_tools(calls)[1].forward("general", before=42)
        self.assertEqual(
            calls, [("read_channel", {"channel": "general", "before": 42})]
        )

    def test_read_channel_rejects_bad_positions(self):
        tool = make_tools([])[1]
        for bad in (0, -1, True, 1.5, "42", forum_tools.MAX_CHANNEL_POSITION + 1):
            with self.assertRaises(ValueError):
                tool.forward("general", before=bad)

    def test_read_channel_rejects_blank_channel(self):
        with self.assertRaises(ValueError):
            make_tools([])[1].forward("  ")

    def test_read_message_requires_both_ids(self):
        calls = []
        tool = make_tools(calls)[2]
        tool.forward("general", "msg-1")
        self.assertEqual(
            calls,
            [("read_message", {"channel": "general", "message_id": "msg-1"})],
        )
        with self.assertRaises(ValueError):
            tool.forward("general", "")

    def test_recent_activity_rejects_conflicting_bookmarks(self):
        with self.assertRaises(ValueError):
            make_tools([])[3].forward(before="a", after="b")

    def test_fresh_client_per_call(self):
        calls = []
        tool = make_tools(calls)[0]
        tool.forward()
        tool.forward()
        self.assertEqual(len(calls), 2)


class FlattenTest(unittest.TestCase):
    def test_joins_text_and_placeholders_non_text(self):
        result = {
            "content": [
                {"type": "text", "text": "one"},
                {"type": "image", "data": "..."},
                {"type": "text", "text": "two"},
            ]
        }
        self.assertEqual(
            forum_tools.flatten_tool_result(result),
            "one\n[image content omitted]\ntwo",
        )

    def test_error_result_gets_prefix_not_exception(self):
        result = {"content": [{"type": "text", "text": "nope"}], "isError": True}
        self.assertEqual(forum_tools.flatten_tool_result(result), "Error: nope")

    def test_malformed_results_are_safe(self):
        self.assertEqual(forum_tools.flatten_tool_result({"content": "x"}), "")
        self.assertEqual(forum_tools.flatten_tool_result("plain"), "plain")


if __name__ == "__main__":
    unittest.main()
