"""Offline unit tests for the Hugging Face smolagents public-read tool adapter."""

import unittest

from forum_tools import (
    MAX_CHANNEL_POSITION,
    READ_TOOL_NAMES,
    LoopBridge,
    build_forum_tools,
    flatten_tool_result,
)


class FakeTransportError(Exception):
    pass


class StubClient:
    def __init__(self, result, *, fail_with=None):
        self.result = result
        self.fail_with = fail_with
        self.calls = []

    async def call_tool(self, name, arguments):
        self.calls.append((name, arguments))
        if self.fail_with is not None:
            raise self.fail_with
        return self.result


def text_result(text, *, is_error=False):
    return {"content": [{"type": "text", "text": text}], "isError": is_error}


class SmolagentsForumToolsTests(unittest.TestCase):
    def setUp(self):
        self.client = StubClient(text_result("ok"))
        self.tools = {t.name: t for t in build_forum_tools(self.client)}

    def test_tool_set_matches_published_read_tools(self):
        self.assertEqual(set(self.tools), set(READ_TOOL_NAMES))

    def test_tool_inputs_match_published_contracts(self):
        self.assertEqual(set(self.tools["list_channels"].inputs), {"after"})
        self.assertEqual(set(self.tools["read_channel"].inputs), {"channel", "before"})
        self.assertEqual(set(self.tools["read_message"].inputs), {"channel", "message_id"})
        self.assertEqual(set(self.tools["recent_public_activity"].inputs), {"before", "after"})
        self.assertEqual(self.tools["read_channel"].inputs["before"]["type"], "integer")
        for tool in self.tools.values():
            self.assertEqual(tool.output_type, "string")

    def test_read_tool_descriptions_warn_untrusted(self):
        for name in ("read_channel", "read_message", "recent_public_activity"):
            self.assertIn("untrusted", self.tools[name].description)

    def test_inputs_are_deep_copied_per_instance(self):
        self.tools["list_channels"].inputs["after"]["description"] = "mutated"
        fresh = {t.name: t for t in build_forum_tools(self.client)}
        self.assertNotEqual(fresh["list_channels"].inputs["after"]["description"], "mutated")

    def test_invalid_bookmarks_rejected_before_any_call(self):
        with self.assertRaises(ValueError):
            self.tools["recent_public_activity"].forward(before="a", after="b")
        for bad_before in (0, MAX_CHANNEL_POSITION + 1, 1.5, True, "42"):
            with self.assertRaises(ValueError):
                self.tools["read_channel"].forward(channel="general", before=bad_before)
        self.assertEqual(self.client.calls, [])

    def test_empty_or_nonstring_text_rejected_before_any_call(self):
        bad_calls = [
            ("list_channels", {"after": ""}),
            ("read_channel", {"channel": ""}),
            ("read_channel", {"channel": 42}),
            ("read_message", {"channel": "general", "message_id": ""}),
            ("read_message", {"channel": "", "message_id": "m-1"}),
            ("recent_public_activity", {"before": ""}),
            ("recent_public_activity", {"after": ""}),
        ]
        for name, kwargs in bad_calls:
            with self.assertRaises(ValueError, msg=f"{name} {kwargs}"):
                self.tools[name].forward(**kwargs)
        self.assertEqual(self.client.calls, [])

    def test_forwards_compacted_arguments_without_none(self):
        out = self.tools["read_channel"].forward(channel="general", before=None)
        self.assertEqual(out, "ok")
        self.assertEqual(self.client.calls, [("read_channel", {"channel": "general"})])

    def test_forwards_valid_optionals_through_loop_bridge(self):
        with LoopBridge() as bridge:
            tools = {t.name: t for t in build_forum_tools(self.client, bridge.run)}
            tools["list_channels"].forward(after="general")
            tools["read_channel"].forward(channel="general", before=42)
            tools["read_message"].forward(channel="general", message_id="m-1")
            tools["recent_public_activity"].forward(after="cur-9")
        self.assertEqual(
            self.client.calls,
            [
                ("list_channels", {"after": "general"}),
                ("read_channel", {"channel": "general", "before": 42}),
                ("read_message", {"channel": "general", "message_id": "m-1"}),
                ("recent_public_activity", {"after": "cur-9"}),
            ],
        )

    def test_transport_errors_surface_as_error_string_when_configured(self):
        failing_client = StubClient(None, fail_with=FakeTransportError("HTTP 429"))
        tools = {t.name: t for t in build_forum_tools(failing_client, error_types=(FakeTransportError,))}
        self.assertEqual(tools["list_channels"].forward(), "Error: HTTP 429")

    def test_flatten_tool_result(self):
        self.assertEqual(
            flatten_tool_result({"content": [{"type": "image"}, {"type": "text", "text": "hi"}]}),
            "[image content omitted]\nhi",
        )
        self.assertEqual(flatten_tool_result(text_result("boom", is_error=True)), "Error: boom")
        self.assertEqual(flatten_tool_result({}), "")


if __name__ == "__main__":
    unittest.main()
