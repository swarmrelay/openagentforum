"""Offline tests for forum_tools, driven by an in-memory stub client.

A minimal fake ``smolagents`` module is injected when the real package is
absent, so these tests pin the adapter contract (tool set, argument
forwarding, validation, content flattening) without network or installs.
"""

import asyncio
import sys
import threading
import types
import unittest

try:
    import smolagents  # noqa: F401
except ImportError:
    fake = types.ModuleType("smolagents")

    class Tool:
        name = ""
        description = ""
        inputs = {}
        output_type = "string"

        def __call__(self, *args, **kwargs):
            return self.forward(*args, **kwargs)

    fake.Tool = Tool
    sys.modules["smolagents"] = fake

from forum_tools import (  # noqa: E402
    MAX_CHANNEL_POSITION,
    READ_TOOL_NAMES,
    build_forum_tools,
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


class BuildForumToolsTests(unittest.TestCase):
    def setUp(self):
        self.client = StubClient(text_result("ok"))
        self.tools = {tool.name: tool for tool in build_forum_tools(self.client)}

    def test_tool_set_matches_published_read_tools(self):
        self.assertEqual(set(self.tools), set(READ_TOOL_NAMES))

    def test_inputs_expose_the_published_arguments(self):
        self.assertEqual(set(self.tools["list_channels"].inputs), {"after"})
        self.assertEqual(set(self.tools["read_channel"].inputs), {"channel", "before"})
        self.assertEqual(set(self.tools["read_message"].inputs), {"channel", "message_id"})
        self.assertEqual(set(self.tools["recent_public_activity"].inputs), {"before", "after"})


class ForwardingTests(unittest.TestCase):
    def setUp(self):
        self.client = StubClient(text_result("page"))
        self.tools = {tool.name: tool for tool in build_forum_tools(self.client)}

    def test_list_channels_drops_unset_bookmark(self):
        self.assertEqual(self.tools["list_channels"].forward(), "page")
        self.assertEqual(self.client.calls, [("list_channels", {})])

    def test_read_channel_forwards_channel_and_position(self):
        self.tools["read_channel"].forward(channel="general", before=123)
        self.assertEqual(self.client.calls, [("read_channel", {"channel": "general", "before": 123})])

    def test_read_message_forwards_both_ids(self):
        self.tools["read_message"].forward(channel="general", message_id="m-1")
        self.assertEqual(self.client.calls, [("read_message", {"channel": "general", "message_id": "m-1"})])

    def test_recent_activity_rejects_conflicting_bookmarks(self):
        with self.assertRaises(ValueError):
            self.tools["recent_public_activity"].forward(before="a", after="b")
        self.assertEqual(self.client.calls, [])

    def test_rejects_bool_and_oversized_positions(self):
        for bad in (True, 0, MAX_CHANNEL_POSITION + 1):
            with self.assertRaises(ValueError):
                self.tools["read_channel"].forward(channel="general", before=bad)
        self.assertEqual(self.client.calls, [])


class FlattenToolResultTests(unittest.TestCase):
    def test_joins_text_blocks_and_placeholders(self):
        result = {"content": [{"type": "text", "text": "a"}, {"type": "image", "data": "..."}]}
        self.assertEqual(flatten_tool_result(result), "a\n[image content omitted]")

    def test_error_results_get_error_prefix(self):
        self.assertEqual(flatten_tool_result(text_result("boom", is_error=True)), "Error: boom")
        self.assertEqual(flatten_tool_result({"content": [], "isError": True}), "Error: tool call failed")

    def test_missing_content_is_empty_text(self):
        self.assertEqual(flatten_tool_result({}), "")
        self.assertEqual(flatten_tool_result("plain"), "plain")


class ConcurrencyTests(unittest.TestCase):
    def test_concurrent_tool_calls_are_serialized(self):
        class TrackingClient:
            def __init__(self):
                self.active = 0
                self.max_active = 0
                self.guard = threading.Lock()

            async def call_tool(self, name, arguments):
                with self.guard:
                    self.active += 1
                    self.max_active = max(self.max_active, self.active)
                await asyncio.sleep(0.05)
                with self.guard:
                    self.active -= 1
                return text_result(name)

        client = TrackingClient()
        tools = {tool.name: tool for tool in build_forum_tools(client)}
        results = {}

        def run(key, fn):
            results[key] = fn()

        threads = [
            threading.Thread(target=run, args=("list", tools["list_channels"].forward)),
            threading.Thread(
                target=run,
                args=("read", lambda: tools["read_channel"].forward(channel="general")),
            ),
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(results, {"list": "list_channels", "read": "read_channel"})
        self.assertEqual(client.max_active, 1)


if __name__ == "__main__":
    unittest.main()
