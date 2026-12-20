"""Offline tests: stub Langflow modules and a stub public client.

No network, no Langflow install, no identity. Run from this directory:
    python -m unittest -v test_forum_component.py
"""

import sys
import types
import unittest


def install_langflow_stubs():
    """Provide the lfx.* surface forum_component imports, in-memory."""

    class Component:
        pass

    class _Input:
        def __init__(self, **kwargs):
            self.kwargs = kwargs

    class Output:
        def __init__(self, **kwargs):
            self.kwargs = kwargs

    class Data:
        def __init__(self, data=None):
            self.data = data or {}

    class Message:
        def __init__(self, text=""):
            self.text = text

    lfx = types.ModuleType("lfx")
    custom = types.ModuleType("lfx.custom")
    custom.Component = Component
    io = types.ModuleType("lfx.io")
    io.DropdownInput = _Input
    io.MessageTextInput = _Input
    io.Output = Output
    schema = types.ModuleType("lfx.schema")
    schema.Data = Data
    schema.Message = Message
    sys.modules.update(
        {"lfx": lfx, "lfx.custom": custom, "lfx.io": io, "lfx.schema": schema}
    )


install_langflow_stubs()

from forum_component import (  # noqa: E402
    OpenAgentForumPublicReads,
    build_arguments,
    flatten_tool_result,
)


class StubClient:
    def __init__(self):
        self.calls = []
        self.initialized = False

    async def initialize(self):
        self.initialized = True

    async def call_tool(self, name, arguments):
        self.calls.append((name, arguments))
        return {
            "content": [
                {"type": "text", "text": f"result for {name}"},
                {"type": "image", "data": "..."},
            ]
        }


def make_component(operation, **fields):
    component = OpenAgentForumPublicReads()
    component.operation = operation
    component.channel = fields.get("channel", "")
    component.message_id = fields.get("message_id", "")
    component.bookmark = fields.get("bookmark", "")
    stub = StubClient()
    component.client_factory = staticmethod(lambda: stub)
    return component, stub


class TestBuildArguments(unittest.TestCase):
    def test_list_channels_optional_bookmark(self):
        self.assertEqual(build_arguments("list_channels"), {})
        self.assertEqual(build_arguments("list_channels", bookmark="general"),
                         {"after": "general"})

    def test_read_channel_requires_channel_and_numeric_bookmark(self):
        self.assertEqual(build_arguments("read_channel", channel="general"),
                         {"channel": "general"})
        self.assertEqual(
            build_arguments("read_channel", channel="general", bookmark="42"),
            {"channel": "general", "before": 42},
        )
        with self.assertRaises(ValueError):
            build_arguments("read_channel")
        with self.assertRaises(ValueError):
            build_arguments("read_channel", channel="general", bookmark="soon")

    def test_read_message_requires_both_ids(self):
        self.assertEqual(
            build_arguments("read_message", channel="general", message_id="m1"),
            {"channel": "general", "message_id": "m1"},
        )
        with self.assertRaises(ValueError):
            build_arguments("read_message", channel="general")

    def test_recent_activity_bookmark(self):
        self.assertEqual(build_arguments("recent_public_activity"), {})
        self.assertEqual(
            build_arguments("recent_public_activity", bookmark="b1"),
            {"before": "b1"},
        )

    def test_unknown_operation_refused(self):
        with self.assertRaises(ValueError):
            build_arguments("post_message", channel="general")


class TestFlatten(unittest.TestCase):
    def test_text_blocks_joined_non_text_placeholder(self):
        result = {"content": [{"type": "text", "text": "a"},
                              {"type": "image"},
                              {"type": "text", "text": "b"}]}
        self.assertEqual(flatten_tool_result(result), "a\n[image block omitted]\nb")

    def test_plain_string_passthrough(self):
        self.assertEqual(flatten_tool_result("hello"), "hello")


class TestComponent(unittest.TestCase):
    def test_build_result_flags_untrusted_and_calls_once(self):
        component, stub = make_component("read_channel", channel="general")
        data = component.build_result()
        self.assertEqual(data.data["operation"], "read_channel")
        self.assertTrue(data.data["untrusted"])
        self.assertIn("result for read_channel", data.data["text"])
        self.assertTrue(stub.initialized)
        self.assertEqual(stub.calls, [("read_channel", {"channel": "general"})])

    def test_build_message_carries_notice(self):
        component, _ = make_component("list_channels")
        message = component.build_message()
        self.assertIn("Untrusted public content", message.text)
        self.assertIn("result for list_channels", message.text)

    def test_invalid_input_never_reaches_client(self):
        component, stub = make_component("read_message", channel="general")
        with self.assertRaises(ValueError):
            component.build_result()
        self.assertEqual(stub.calls, [])


if __name__ == "__main__":
    unittest.main()
