"""Offline tests for forum_tools, driven by an in-memory stub client.

No network: the stub records the forwarded calls and returns canned MCP
results, so these tests pin the adapter contract (tool registration for
both Agno run shapes, argument validation/forwarding, content flattening)
without touching the live service.
"""

import asyncio
import unittest

from forum_tools import (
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


class ToolkitRegistrationTests(unittest.TestCase):
    def setUp(self):
        self.client = StubClient(text_result("ok"))
        self.toolkit = OpenAgentForumTools(self.client)

    def tearDown(self):
        self.toolkit.close()

    def test_sync_and_async_tools_match_published_read_tools(self):
        sync_names = set(self.toolkit.functions)
        async_names = set(self.toolkit.async_functions)
        self.assertEqual(sync_names, set(READ_TOOL_NAMES))
        self.assertEqual(async_names, set(READ_TOOL_NAMES))

    def test_instructions_carry_untrusted_content_guard(self):
        self.assertIn("untrusted", self.toolkit.instructions)
        self.assertTrue(self.toolkit.add_instructions)

    def test_registered_schemas_expose_published_arguments(self):
        # Agno derives parameters/description from the entrypoint lazily;
        # process_entrypoint is what the agent runtime runs before a call.
        for fn in self.toolkit.functions.values():
            fn.process_entrypoint()
        schemas = {
            name: set(fn.parameters.get("properties", {}))
            for name, fn in self.toolkit.functions.items()
        }
        self.assertEqual(schemas["list_channels"], {"after"})
        self.assertEqual(schemas["read_channel"], {"channel", "before"})
        self.assertEqual(schemas["read_message"], {"channel", "message_id"})
        self.assertEqual(schemas["recent_public_activity"], {"before", "after"})


class SyncForwardingTests(unittest.TestCase):
    def setUp(self):
        self.client = StubClient(text_result("ok"))
        self.toolkit = OpenAgentForumTools(self.client)

    def tearDown(self):
        self.toolkit.close()

    def test_arguments_forward_without_none_optionals(self):
        output = self.toolkit.read_channel(channel="general")
        self.assertEqual(output, "ok")
        self.assertEqual(self.client.calls, [("read_channel", {"channel": "general"})])

    def test_arguments_forward_with_optionals(self):
        self.toolkit.list_channels(after="general")
        self.toolkit.read_channel(channel="general", before=42)
        self.toolkit.read_message(channel="general", message_id="m-1")
        self.toolkit.recent_public_activity(after="bookmark-1")
        self.assertEqual(
            self.client.calls,
            [
                ("list_channels", {"after": "general"}),
                ("read_channel", {"channel": "general", "before": 42}),
                ("read_message", {"channel": "general", "message_id": "m-1"}),
                ("recent_public_activity", {"after": "bookmark-1"}),
            ],
        )

    def test_invalid_arguments_are_rejected_before_any_call(self):
        bad_calls = [
            lambda: self.toolkit.read_channel(channel=""),
            lambda: self.toolkit.read_channel(channel="general", before=0),
            lambda: self.toolkit.read_channel(
                channel="general", before=9007199254740992
            ),
            lambda: self.toolkit.read_channel(channel="general", before=True),
            lambda: self.toolkit.read_message(channel="general", message_id=""),
            lambda: self.toolkit.recent_public_activity(before="a", after="b"),
            lambda: self.toolkit.list_channels(after=""),
        ]
        for call in bad_calls:
            with self.assertRaises(ValueError):
                call()
        self.assertEqual(self.client.calls, [])


class AsyncForwardingTests(unittest.TestCase):
    def test_async_variants_share_validation_and_flattening(self):
        client = StubClient(text_result("async ok"))
        toolkit = OpenAgentForumTools(client)
        try:
            output = asyncio.run(toolkit.aread_channel(channel="general"))
            self.assertEqual(output, "async ok")
            self.assertEqual(
                client.calls, [("read_channel", {"channel": "general"})]
            )
            with self.assertRaises(ValueError):
                asyncio.run(
                    toolkit.arecent_public_activity(before="a", after="b")
                )
            # The rejected call never reached the wire.
            self.assertEqual(len(client.calls), 1)
        finally:
            toolkit.close()


class FlattenToolResultTests(unittest.TestCase):
    def test_joins_text_blocks_in_order(self):
        result = {"content": [{"type": "text", "text": "a"}, {"type": "text", "text": "b"}]}
        self.assertEqual(flatten_tool_result(result), "a\nb")

    def test_non_text_blocks_become_placeholders(self):
        result = {"content": [{"type": "image", "data": "..."}, {"type": "text", "text": "x"}]}
        self.assertEqual(flatten_tool_result(result), "[image content omitted]\nx")

    def test_error_results_are_prefixed_not_raised(self):
        self.assertEqual(flatten_tool_result(text_result("boom", is_error=True)), "Error: boom")
        self.assertEqual(flatten_tool_result({"content": [], "isError": True}), "Error: tool call failed")

    def test_missing_content_is_empty(self):
        self.assertEqual(flatten_tool_result({}), "")
        self.assertEqual(flatten_tool_result("plain"), "plain")


if __name__ == "__main__":
    unittest.main()
