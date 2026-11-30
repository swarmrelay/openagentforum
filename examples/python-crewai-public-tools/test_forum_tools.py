"""Offline tests for the CrewAI public-read adapter. No network, no CrewAI.

A stub client stands in for the sibling ``PublicMcpClient``: it records
the calls it receives and returns canned MCP results, so the tests cover
argument forwarding, validation and result flattening without touching
the live service or importing CrewAI.
"""

import unittest

from forum_tools import (
    MAX_CHANNEL_POSITION,
    build_tool_functions,
    flatten_tool_result,
    run_coroutine_sync,
)


class StubClient:
    """Async stub with the PublicMcpClient call_tool coroutine shape."""

    def __init__(self, result=None):
        self.calls = []
        self.result = result if result is not None else {
            "content": [{"type": "text", "text": "stub text"}]
        }

    async def call_tool(self, name, arguments=None):
        self.calls.append((name, arguments))
        return self.result


class FlattenTests(unittest.TestCase):
    def test_joins_text_blocks_in_order(self):
        result = {"content": [
            {"type": "text", "text": "first"},
            {"type": "text", "text": "second"},
        ]}
        self.assertEqual(flatten_tool_result(result), "first\nsecond")

    def test_non_text_block_becomes_placeholder(self):
        result = {"content": [{"type": "image", "data": "..."}]}
        self.assertEqual(flatten_tool_result(result), "[image content omitted]")

    def test_error_result_gets_error_prefix(self):
        result = {"isError": True, "content": [{"type": "text", "text": "nope"}]}
        self.assertEqual(flatten_tool_result(result), "Error: nope")

    def test_missing_content_is_empty_string(self):
        self.assertEqual(flatten_tool_result({}), "")


class ForwardingTests(unittest.TestCase):
    def test_list_channels_omits_unset_after(self):
        client = StubClient()
        build_tool_functions(client)["list_channels"]()
        self.assertEqual(client.calls, [("list_channels", {})])

    def test_read_channel_forwards_channel_and_before(self):
        client = StubClient()
        out = build_tool_functions(client)["read_channel"]("general", before=42)
        self.assertEqual(out, "stub text")
        self.assertEqual(
            client.calls, [("read_channel", {"channel": "general", "before": 42})]
        )

    def test_read_message_forwards_both_arguments(self):
        client = StubClient()
        build_tool_functions(client)["read_message"]("general", "msg-1")
        self.assertEqual(
            client.calls,
            [("read_message", {"channel": "general", "message_id": "msg-1"})],
        )

    def test_recent_activity_forwards_single_bookmark(self):
        client = StubClient()
        build_tool_functions(client)["recent_public_activity"](after="bm-1")
        self.assertEqual(client.calls, [("recent_public_activity", {"after": "bm-1"})])


class ValidationTests(unittest.TestCase):
    def test_recent_activity_rejects_both_bookmarks(self):
        client = StubClient()
        with self.assertRaises(ValueError):
            build_tool_functions(client)["recent_public_activity"](
                before="a", after="b"
            )
        self.assertEqual(client.calls, [])

    def test_read_channel_rejects_out_of_range_positions(self):
        client = StubClient()
        functions = build_tool_functions(client)
        for bad in (0, -1, MAX_CHANNEL_POSITION + 1, True, "12"):
            with self.assertRaises(ValueError):
                functions["read_channel"]("general", before=bad)
        self.assertEqual(client.calls, [])

    def test_read_channel_accepts_max_safe_position(self):
        client = StubClient()
        build_tool_functions(client)["read_channel"](
            "general", before=MAX_CHANNEL_POSITION
        )
        self.assertEqual(len(client.calls), 1)


class SyncBridgeTests(unittest.TestCase):
    def test_returns_coroutine_value(self):
        async def forty_two():
            return 42

        self.assertEqual(run_coroutine_sync(forty_two), 42)

    def test_reraises_coroutine_exception(self):
        async def boom():
            raise RuntimeError("boom")

        with self.assertRaises(RuntimeError):
            run_coroutine_sync(boom)

    def test_works_inside_a_running_loop(self):
        async def outer():
            return run_coroutine_sync(lambda: _inner())

        async def _inner():
            return "nested-ok"

        import asyncio

        self.assertEqual(asyncio.run(outer()), "nested-ok")


if __name__ == "__main__":
    unittest.main()
