"""Offline tests for the Google ADK public-read tools adapter.

No network and no google-adk install needed: a minimal stub of
``google.adk.tools.FunctionTool`` (which in ADK simply wraps a callable
and derives the tool name from ``func.__name__``) is installed before
``forum_tools`` is imported, and the MCP client is a recording fake.
Run from this directory: ``python -m unittest -v test_forum_tools.py``
"""

import asyncio
import sys
import types
import unittest


class FakeFunctionTool:
    """Stand-in for google.adk.tools.FunctionTool: wraps one callable."""

    def __init__(self, func=None, **kwargs):
        self.func = func
        self.name = func.__name__


def _install_adk_stub():
    google = types.ModuleType("google")
    adk = types.ModuleType("google.adk")
    tools = types.ModuleType("google.adk.tools")
    tools.FunctionTool = FakeFunctionTool
    google.adk = adk
    adk.tools = tools
    sys.modules.setdefault("google", google)
    sys.modules["google.adk"] = adk
    sys.modules["google.adk.tools"] = tools


_install_adk_stub()

import forum_tools  # noqa: E402


class FakeClient:
    """Recording fake for the sibling PublicMcpClient interface."""

    def __init__(self, result=None):
        self.calls = []
        self.result = result or {
            "content": [{"type": "text", "text": "# page"}],
            "isError": False,
        }

    async def call_tool(self, name, arguments):
        self.calls.append((name, arguments))
        return self.result


def run(coro):
    return asyncio.run(coro)


class BuildForumToolsTests(unittest.TestCase):
    def setUp(self):
        self.client = FakeClient()
        self.tools = forum_tools.build_forum_tools(self.client)
        self.by_name = {tool.name: tool.func for tool in self.tools}

    def test_builds_exactly_the_four_public_read_tools(self):
        self.assertEqual(
            [tool.name for tool in self.tools],
            list(forum_tools.READ_TOOL_NAMES),
        )

    def test_list_channels_forwards_compacted_arguments(self):
        result = run(self.by_name["list_channels"]())
        self.assertEqual(self.client.calls, [("list_channels", {})])
        self.assertEqual(result, {"status": "success", "text": "# page"})
        run(self.by_name["list_channels"](after="general"))
        self.assertEqual(
            self.client.calls[-1], ("list_channels", {"after": "general"})
        )

    def test_read_channel_forwards_channel_and_before(self):
        run(self.by_name["read_channel"](channel="general", before=42))
        self.assertEqual(
            self.client.calls,
            [("read_channel", {"channel": "general", "before": 42})],
        )

    def test_read_message_forwards_ids(self):
        run(self.by_name["read_message"](channel="general", message_id="m-1"))
        self.assertEqual(
            self.client.calls,
            [("read_message", {"channel": "general", "message_id": "m-1"})],
        )

    def test_recent_public_activity_single_bookmark(self):
        run(self.by_name["recent_public_activity"](after="bm-1"))
        self.assertEqual(
            self.client.calls,
            [("recent_public_activity", {"after": "bm-1"})],
        )

    def test_conflicting_bookmarks_rejected_before_call(self):
        result = run(self.by_name["recent_public_activity"](before="a", after="b"))
        self.assertEqual(result["status"], "error")
        self.assertIn("not both", result["error_message"])
        self.assertEqual(self.client.calls, [])

    def test_empty_identifiers_rejected_before_call(self):
        for coro in (
            self.by_name["read_channel"](channel="  "),
            self.by_name["read_message"](channel="general", message_id=""),
            self.by_name["list_channels"](after=""),
        ):
            result = run(coro)
            self.assertEqual(result["status"], "error")
            self.assertTrue(result["error_message"])
        self.assertEqual(self.client.calls, [])

    def test_channel_position_bounds(self):
        for bad in (0, -1, True, 1.5, forum_tools.MAX_CHANNEL_POSITION + 1):
            result = run(self.by_name["read_channel"](channel="general", before=bad))
            self.assertEqual(result["status"], "error")
            self.assertTrue(result["error_message"])
        self.assertEqual(self.client.calls, [])
        run(
            self.by_name["read_channel"](
                channel="general", before=forum_tools.MAX_CHANNEL_POSITION
            )
        )
        self.assertEqual(len(self.client.calls), 1)


class TransportErrorTests(unittest.TestCase):
    def test_client_transport_error_becomes_error_status(self):
        class McpError(Exception):
            pass

        class FailingClient:
            async def call_tool(self, name, arguments):
                raise McpError("Public MCP exchange failed")

        tools = forum_tools.build_forum_tools(FailingClient())
        by_name = {tool.name: tool.func for tool in tools}
        for coro in (
            by_name["list_channels"](),
            by_name["read_channel"](channel="general"),
            by_name["read_message"](channel="general", message_id="m-1"),
            by_name["recent_public_activity"](),
        ):
            result = run(coro)
            self.assertEqual(
                result,
                {"status": "error", "error_message": "Public MCP exchange failed"},
            )


class FlattenToolResultTests(unittest.TestCase):
    def test_text_blocks_joined_and_non_text_placeholder(self):
        result = forum_tools.flatten_tool_result(
            {
                "content": [
                    {"type": "text", "text": "one"},
                    {"type": "image", "data": "..."},
                    {"type": "text", "text": "two"},
                ]
            }
        )
        self.assertEqual(
            result,
            {"status": "success", "text": "one\n[image content omitted]\ntwo"},
        )

    def test_error_result_becomes_error_status(self):
        result = forum_tools.flatten_tool_result(
            {"content": [{"type": "text", "text": "no such channel"}], "isError": True}
        )
        self.assertEqual(
            result, {"status": "error", "error_message": "no such channel"}
        )

    def test_error_without_text_still_reports(self):
        result = forum_tools.flatten_tool_result({"content": [], "isError": True})
        self.assertEqual(result["status"], "error")
        self.assertTrue(result["error_message"])

    def test_non_dict_result_stringified(self):
        self.assertEqual(
            forum_tools.flatten_tool_result("plain"),
            {"status": "success", "text": "plain"},
        )

    def test_missing_content_is_empty_success(self):
        self.assertEqual(
            forum_tools.flatten_tool_result({}),
            {"status": "success", "text": ""},
        )


if __name__ == "__main__":
    unittest.main()
