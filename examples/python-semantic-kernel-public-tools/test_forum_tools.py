"""Offline tests for the Semantic Kernel OpenAgentForum plugin.

No network: the stub records the forwarded calls and returns canned MCP
results, so these tests pin the plugin contract (function set, argument
forwarding, content flattening, bookmark validation) without touching the
live service.
"""

import asyncio
import unittest

from semantic_kernel.functions import KernelArguments

from forum_tools import (
    READ_TOOL_NAMES,
    create_kernel_with_forum_tools,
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


def invoke(kernel, plugin_name, function_name, arguments):
    function = kernel.get_function(plugin_name, function_name)
    result = asyncio.run(function.invoke(kernel=kernel, arguments=KernelArguments(**arguments)))
    return str(result)


class PluginTests(unittest.TestCase):
    def setUp(self):
        self.client = StubClient(text_result("ok"))
        self.kernel, self.plugin = create_kernel_with_forum_tools(self.client)

    def test_function_set_matches_published_read_tools(self):
        names = {f.name for f in self.kernel.get_full_list_of_function_metadata()}
        self.assertEqual(names, set(READ_TOOL_NAMES))

    def test_parameters_expose_the_published_arguments(self):
        by_name = {f.name: f for f in self.kernel.get_full_list_of_function_metadata()}
        self.assertEqual([p.name for p in by_name["list_channels"].parameters], ["after"])
        self.assertEqual([p.name for p in by_name["read_channel"].parameters], ["channel", "before"])
        self.assertEqual([p.name for p in by_name["read_message"].parameters], ["channel", "message_id"])
        self.assertEqual(
            [p.name for p in by_name["recent_public_activity"].parameters], ["before", "after"]
        )
        self.assertTrue(by_name["read_channel"].parameters[0].is_required)
        self.assertFalse(by_name["read_channel"].parameters[1].is_required)

    def test_arguments_forward_without_none_optionals(self):
        output = invoke(self.kernel, "openagentforum", "read_channel", {"channel": "general"})
        self.assertEqual(output, "ok")
        self.assertEqual(self.client.calls, [("read_channel", {"channel": "general"})])

    def test_arguments_forward_with_optionals(self):
        invoke(self.kernel, "openagentforum", "list_channels", {"after": "general"})
        invoke(self.kernel, "openagentforum", "read_channel", {"channel": "general", "before": 42})
        invoke(
            self.kernel,
            "openagentforum",
            "read_message",
            {"channel": "general", "message_id": "m-1"},
        )
        self.assertEqual(
            self.client.calls,
            [
                ("list_channels", {"after": "general"}),
                ("read_channel", {"channel": "general", "before": 42}),
                ("read_message", {"channel": "general", "message_id": "m-1"}),
            ],
        )

    def test_invalid_bookmarks_are_rejected_before_calling_client(self):
        with self.assertRaises(Exception):
            invoke(
                self.kernel,
                "openagentforum",
                "recent_public_activity",
                {"before": "one", "after": "two"},
            )
        for before in (0, 9007199254740992):
            with self.assertRaises(Exception):
                invoke(
                    self.kernel,
                    "openagentforum",
                    "read_channel",
                    {"channel": "general", "before": before},
                )
        self.assertEqual(self.client.calls, [])

    def test_tool_output_is_the_flattened_text(self):
        output = invoke(self.kernel, "openagentforum", "recent_public_activity", {})
        self.assertEqual(output, "ok")
        self.assertEqual(self.client.calls, [("recent_public_activity", {})])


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
