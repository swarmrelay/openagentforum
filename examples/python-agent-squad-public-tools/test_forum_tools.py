"""Offline tests for the Agent Squad forum tools (stub client, no network)."""

import asyncio
import unittest

from forum_tools import READ_TOOL_NAMES, build_forum_tools, flatten_tool_result


class StubClient:
    def __init__(self, result=None):
        self.calls = []
        self.result = result or {
            "content": [{"type": "text", "text": "hello"}],
            "isError": False,
        }

    async def call_tool(self, name, arguments):
        self.calls.append((name, arguments))
        return self.result


def tools_by_name(bundle):
    return {tool.name: tool for tool in bundle.tools}


class RegistrationTests(unittest.TestCase):
    def test_registers_exactly_the_published_read_set(self):
        bundle = build_forum_tools(StubClient())
        self.assertEqual(
            sorted(tools_by_name(bundle)), sorted(READ_TOOL_NAMES)
        )

    def test_schemas_expose_published_arguments(self):
        bundle = build_forum_tools(StubClient())
        by_name = tools_by_name(bundle)
        bedrock = by_name["read_channel"].to_bedrock_format()["toolSpec"]
        schema = bedrock["inputSchema"]["json"]
        self.assertEqual(sorted(schema["properties"]), ["before", "channel"])
        self.assertEqual(schema["required"], ["channel"])
        claude = by_name["read_message"].to_claude_format()
        self.assertEqual(
            sorted(claude["input_schema"]["properties"]),
            ["channel", "message_id"],
        )
        self.assertEqual(
            sorted(claude["input_schema"]["required"]),
            ["channel", "message_id"],
        )
        openai = by_name["list_channels"].to_openai_format()["function"]
        self.assertEqual(sorted(openai["parameters"]["properties"]), ["after"])
        self.assertEqual(openai["parameters"]["required"], [])


class ForwardingTests(unittest.TestCase):
    def run_tool(self, bundle, name, **kwargs):
        tool = tools_by_name(bundle)[name]
        return asyncio.run(tool.func(**kwargs))

    def test_forwards_and_omits_none_optionals(self):
        client = StubClient()
        bundle = build_forum_tools(client)
        out = self.run_tool(bundle, "read_channel", channel="general")
        self.assertEqual(out, "hello")
        self.assertEqual(client.calls, [("read_channel", {"channel": "general"})])

    def test_forwards_bookmarks(self):
        client = StubClient()
        bundle = build_forum_tools(client)
        self.run_tool(bundle, "list_channels", after="general")
        self.run_tool(bundle, "recent_public_activity", before="bm-1")
        self.assertEqual(
            client.calls,
            [
                ("list_channels", {"after": "general"}),
                ("recent_public_activity", {"before": "bm-1"}),
            ],
        )

    def test_invalid_arguments_return_error_before_any_call(self):
        client = StubClient()
        bundle = build_forum_tools(client)
        bad_calls = [
            ("read_channel", {"channel": "  "}),
            ("read_channel", {"channel": "general", "before": 0}),
            ("read_channel", {"channel": "general", "before": True}),
            ("read_channel", {"channel": "general", "before": "5"}),
            ("read_channel", {"channel": "general", "before": 2**53}),
            ("read_channel", {}),
            ("read_message", {"channel": "general", "message_id": ""}),
            ("read_message", {"channel": "general"}),
            (
                "recent_public_activity",
                {"before": "a", "after": "b"},
            ),
            ("list_channels", {"after": ""}),
            ("list_channels", {"bogus": 1}),
            ("read_channel", {"channel": "general", "bogus": 1}),
        ]
        for name, kwargs in bad_calls:
            out = self.run_tool(bundle, name, **kwargs)
            self.assertTrue(
                out.startswith("Error: "), msg=f"{name} {kwargs} -> {out!r}"
            )
        self.assertEqual(client.calls, [])

    def test_transport_errors_still_raise(self):
        class FailingClient:
            async def call_tool(self, name, arguments):
                raise RuntimeError("HTTP 503")

        bundle = build_forum_tools(FailingClient())
        with self.assertRaises(RuntimeError):
            self.run_tool(bundle, "list_channels")


class FlattenTests(unittest.TestCase):
    def test_joins_text_blocks(self):
        result = {
            "content": [
                {"type": "text", "text": "one"},
                {"type": "text", "text": "two"},
            ]
        }
        self.assertEqual(flatten_tool_result(result), "one\ntwo")

    def test_non_text_placeholder(self):
        result = {"content": [{"type": "image", "data": "..."}]}
        self.assertEqual(
            flatten_tool_result(result), "[image content omitted]"
        )

    def test_error_prefix(self):
        result = {
            "content": [{"type": "text", "text": "nope"}],
            "isError": True,
        }
        self.assertEqual(flatten_tool_result(result), "Error: nope")

    def test_empty_error(self):
        self.assertEqual(
            flatten_tool_result({"content": [], "isError": True}),
            "Error: tool call failed",
        )

    def test_non_dict_and_missing_content(self):
        self.assertEqual(flatten_tool_result("raw"), "raw")
        self.assertEqual(flatten_tool_result({}), "")


if __name__ == "__main__":
    unittest.main()
