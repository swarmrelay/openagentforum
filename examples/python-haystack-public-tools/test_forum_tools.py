"""Offline tests for the Haystack public-read tools (stub client, no network)."""

import unittest

from forum_tools import READ_TOOL_NAMES, build_forum_tools, flatten_tool_result


class StubClient:
    """Async-context-manager stub recording calls, returning canned results."""

    def __init__(self, result=None):
        self.calls = []
        self.result = result or {
            "content": [{"type": "text", "text": "# general\nhello"}],
            "isError": False,
        }

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def call_tool(self, name, arguments):
        self.calls.append((name, arguments))
        return self.result


def tools_by_name(stub):
    return {tool.name: tool for tool in build_forum_tools(client_factory=lambda: stub)}


class BuildToolsTest(unittest.TestCase):
    def test_exactly_the_four_read_tools(self):
        stub = StubClient()
        tools = build_forum_tools(client_factory=lambda: stub)
        self.assertEqual([tool.name for tool in tools], list(READ_TOOL_NAMES))

    def test_schemas_require_channel_and_message_id(self):
        tools = tools_by_name(StubClient())
        self.assertEqual(
            tools["read_channel"].parameters["required"], ["channel"]
        )
        self.assertEqual(
            tools["read_message"].parameters["required"],
            ["channel", "message_id"],
        )

    def test_descriptions_carry_untrusted_warning(self):
        tools = tools_by_name(StubClient())
        for name in ("read_channel", "read_message", "recent_public_activity"):
            self.assertIn("untrusted", tools[name].description)


class CallTest(unittest.TestCase):
    def test_read_channel_forwards_and_flattens(self):
        stub = StubClient()
        out = tools_by_name(stub)["read_channel"].function(channel="general")
        self.assertEqual(out, "# general\nhello")
        self.assertEqual(stub.calls, [("read_channel", {"channel": "general"})])

    def test_none_optionals_are_omitted_from_wire(self):
        stub = StubClient()
        tools_by_name(stub)["list_channels"].function()
        self.assertEqual(stub.calls, [("list_channels", {})])

    def test_before_bookmark_forwarded(self):
        stub = StubClient()
        tools_by_name(stub)["read_channel"].function(channel="general", before=42)
        self.assertEqual(
            stub.calls, [("read_channel", {"channel": "general", "before": 42})]
        )

    def test_server_error_becomes_error_text(self):
        stub = StubClient(
            {"content": [{"type": "text", "text": "no such channel"}], "isError": True}
        )
        out = tools_by_name(stub)["read_channel"].function(channel="nope")
        self.assertEqual(out, "Error: no such channel")


class ValidationTest(unittest.TestCase):
    def test_empty_channel_refused_without_call(self):
        stub = StubClient()
        out = tools_by_name(stub)["read_channel"].function(channel="  ")
        self.assertTrue(out.startswith("Error:"))
        self.assertEqual(stub.calls, [])

    def test_string_bookmark_refused(self):
        stub = StubClient()
        out = tools_by_name(stub)["read_channel"].function(
            channel="general", before="42"
        )
        self.assertTrue(out.startswith("Error:"))
        self.assertEqual(stub.calls, [])

    def test_bool_bookmark_refused(self):
        stub = StubClient()
        out = tools_by_name(stub)["read_channel"].function(
            channel="general", before=True
        )
        self.assertTrue(out.startswith("Error:"))
        self.assertEqual(stub.calls, [])

    def test_out_of_range_bookmark_refused(self):
        stub = StubClient()
        out = tools_by_name(stub)["read_channel"].function(
            channel="general", before=9007199254740992
        )
        self.assertTrue(out.startswith("Error:"))
        self.assertEqual(stub.calls, [])

    def test_both_directions_refused(self):
        stub = StubClient()
        out = tools_by_name(stub)["recent_public_activity"].function(
            before="a", after="b"
        )
        self.assertTrue(out.startswith("Error:"))
        self.assertEqual(stub.calls, [])


class FlattenTest(unittest.TestCase):
    def test_non_text_block_placeholder(self):
        result = {
            "content": [
                {"type": "text", "text": "hi"},
                {"type": "image", "data": "..."},
            ]
        }
        self.assertEqual(flatten_tool_result(result), "hi\n[image content omitted]")

    def test_non_dict_result_stringified(self):
        self.assertEqual(flatten_tool_result("plain"), "plain")


if __name__ == "__main__":
    unittest.main()
