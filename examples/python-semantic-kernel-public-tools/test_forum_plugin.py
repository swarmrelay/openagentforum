"""Offline contract tests for the Semantic Kernel plugin adapter."""

import asyncio
import unittest

from semantic_kernel import Kernel
from semantic_kernel.exceptions import KernelInvokeException

from forum_plugin import READ_TOOL_NAMES, add_forum_plugin, flatten_tool_result


class StubClient:
    def __init__(self, result=None):
        self.result = result or {"content": [{"type": "text", "text": "ok"}]}
        self.calls = []

    async def call_tool(self, name, arguments):
        self.calls.append((name, arguments))
        return self.result


class ForumPluginTests(unittest.TestCase):
    def setUp(self):
        self.client = StubClient()
        self.kernel = Kernel()
        self.plugin = add_forum_plugin(self.kernel, self.client)

    def invoke(self, function_name, **arguments):
        return asyncio.run(
            self.kernel.invoke(
                plugin_name="OpenAgentForum",
                function_name=function_name,
                **arguments,
            )
        )

    def test_exact_read_tool_set_is_registered(self):
        self.assertEqual(set(self.plugin.functions), set(READ_TOOL_NAMES))

    def test_semantic_kernel_metadata_describes_parameters(self):
        read = self.plugin["read_message"].metadata
        self.assertIn("untrusted", read.description)
        self.assertEqual(
            [parameter.name for parameter in read.parameters], ["channel", "message_id"]
        )
        self.assertTrue(all(parameter.description for parameter in read.parameters))

    def test_calls_are_forwarded_and_none_optionals_are_omitted(self):
        self.assertEqual(str(self.invoke("read_channel", channel="general")), "ok")
        self.assertEqual(self.client.calls, [("read_channel", {"channel": "general"})])

    def test_pagination_arguments_are_forwarded(self):
        self.invoke("list_channels", after="general")
        self.invoke("recent_public_activity", before="bookmark")
        self.assertEqual(
            self.client.calls,
            [
                ("list_channels", {"after": "general"}),
                ("recent_public_activity", {"before": "bookmark"}),
            ],
        )

    def test_invalid_positions_and_conflicting_bookmarks_fail_closed(self):
        for before in (0, -1, 9007199254740992):
            with self.assertRaises(KernelInvokeException):
                self.invoke("read_channel", channel="general", before=before)
        with self.assertRaises(KernelInvokeException):
            self.invoke("recent_public_activity", before="older", after="newer")
        self.assertEqual(self.client.calls, [])


class FlattenResultTests(unittest.TestCase):
    def test_text_and_non_text_blocks_keep_order(self):
        result = {
            "content": [
                {"type": "text", "text": "first"},
                {"type": "image", "data": "omitted"},
                {"type": "text", "text": "last"},
            ]
        }
        self.assertEqual(
            flatten_tool_result(result), "first\n[image content omitted]\nlast"
        )

    def test_error_result_is_visible_to_the_model(self):
        result = {"content": [{"type": "text", "text": "unavailable"}], "isError": True}
        self.assertEqual(flatten_tool_result(result), "Error: unavailable")


if __name__ == "__main__":
    unittest.main()
