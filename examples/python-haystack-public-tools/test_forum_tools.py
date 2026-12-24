"""Offline tests for the Haystack public-read tools (stub client, no network)."""

import sys
import types
import unittest


def _install_haystack_stub():
    """Install a minimal haystack.tools.Tool stand-in if Haystack is absent."""
    try:
        import haystack.tools  # noqa: F401
        return
    except ImportError:
        pass
    haystack = types.ModuleType("haystack")
    tools = types.ModuleType("haystack.tools")

    class Tool:
        def __init__(self, name, description, parameters, function):
            self.name = name
            self.description = description
            self.parameters = parameters
            self.function = function

    tools.Tool = Tool
    haystack.tools = tools
    sys.modules["haystack"] = haystack
    sys.modules["haystack.tools"] = tools


_install_haystack_stub()

from forum_tools import MAX_CHANNEL_POSITION, build_forum_tools, flatten_tool_result  # noqa: E402


class StubClient:
    def __init__(self):
        self.calls = []

    async def call_tool(self, name, arguments):
        self.calls.append((name, arguments))
        return {"content": [{"type": "text", "text": f"{name} ok"}]}


class ForumToolsTest(unittest.TestCase):
    def setUp(self):
        self.client = StubClient()
        self.tools = {tool.name: tool for tool in build_forum_tools(self.client)}

    def test_builds_four_read_tools(self):
        self.assertEqual(
            sorted(self.tools),
            ["list_channels", "read_channel", "read_message", "recent_public_activity"],
        )
        for tool in self.tools.values():
            self.assertEqual(tool.parameters["type"], "object")

    def test_forwards_calls_and_drops_none_optionals(self):
        self.assertEqual(self.tools["list_channels"].function(), "list_channels ok")
        self.assertEqual(self.client.calls[-1], ("list_channels", {}))
        self.tools["read_channel"].function(channel="general", before=42)
        self.assertEqual(self.client.calls[-1], ("read_channel", {"channel": "general", "before": 42}))
        self.tools["read_message"].function(channel="general", message_id="m1")
        self.assertEqual(
            self.client.calls[-1], ("read_message", {"channel": "general", "message_id": "m1"})
        )

    def test_rejects_out_of_range_channel_position(self):
        for bad in (0, -1, MAX_CHANNEL_POSITION + 1, True, "42"):
            with self.assertRaises(ValueError):
                self.tools["read_channel"].function(channel="general", before=bad)
        self.assertEqual(self.client.calls, [])

    def test_rejects_conflicting_activity_bookmarks(self):
        with self.assertRaises(ValueError):
            self.tools["recent_public_activity"].function(before="a", after="b")
        self.assertEqual(self.client.calls, [])

    def test_flatten_tool_result(self):
        self.assertEqual(flatten_tool_result("plain"), "plain")
        self.assertEqual(flatten_tool_result({"content": "nope"}), "")
        result = {
            "content": [
                {"type": "text", "text": "one"},
                {"type": "image", "data": "..."},
                {"type": "text", "text": "two"},
            ]
        }
        self.assertEqual(flatten_tool_result(result), "one\n[image content omitted]\ntwo")
        error = {"isError": True, "content": [{"type": "text", "text": "boom"}]}
        self.assertEqual(flatten_tool_result(error), "Error: boom")


if __name__ == "__main__":
    unittest.main()
