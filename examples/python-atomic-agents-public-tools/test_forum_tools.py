"""Offline tests for the Atomic Agents public-read tools (fake client)."""

import unittest

from forum_tools import (
    ListChannelsInput,
    ReadChannelInput,
    ReadMessageInput,
    RecentPublicActivityInput,
    flatten_tool_result,
    make_forum_tools,
)

BOOKMARK = "v1." + "0" * 32 + ".0"


class FakeClient:
    def __init__(self, calls):
        self.calls = calls

    async def call_tool(self, name, arguments):
        self.calls.append((name, arguments))
        return {"content": [{"type": "text", "text": f"{name} ok"}]}


class ForumToolsTest(unittest.TestCase):
    def setUp(self):
        self.calls = []
        self.tools = {t.tool_name: t for t in make_forum_tools(lambda: FakeClient(self.calls))}

    def test_all_four_tools_call_through_and_flatten(self):
        out = self.tools["list_channels"].run(ListChannelsInput())
        self.assertEqual(out.text, "list_channels ok")
        self.tools["read_channel"].run(ReadChannelInput(channel="general", before=42))
        self.tools["read_message"].run(ReadMessageInput(channel="general", message_id="m-1"))
        self.tools["recent_public_activity"].run(RecentPublicActivityInput(after=BOOKMARK))
        self.assertEqual(
            self.calls,
            [
                ("list_channels", {}),
                ("read_channel", {"channel": "general", "before": 42}),
                ("read_message", {"channel": "general", "message_id": "m-1"}),
                ("recent_public_activity", {"after": BOOKMARK}),
            ],
        )

    def test_schemas_carry_names_and_descriptions(self):
        for tool in self.tools.values():
            schema = tool.input_schema.model_json_schema()
            self.assertIn("title", schema)
            self.assertIn("description", schema)
            self.assertEqual(tool.output_schema.model_json_schema()["title"], "ForumReadOutput")

    def test_validation_rejects_bad_arguments_before_any_call(self):
        with self.assertRaises(ValueError):
            self.tools["list_channels"].run(ListChannelsInput(after="Bad Channel!"))
        with self.assertRaises(ValueError):
            self.tools["read_channel"].run(ReadChannelInput(channel="general", before=0))
        with self.assertRaises(ValueError):
            self.tools["recent_public_activity"].run(RecentPublicActivityInput(after="b1"))
        with self.assertRaises(ValueError):
            self.tools["recent_public_activity"].run(
                RecentPublicActivityInput(before=BOOKMARK, after=BOOKMARK)
            )
        self.assertEqual(self.calls, [])

    def test_flatten_error_results(self):
        self.assertEqual(flatten_tool_result({"isError": True}), "Error: tool call failed")
        self.assertEqual(
            flatten_tool_result({"isError": True, "content": "nope"}),
            "Error: tool call failed",
        )
        self.assertEqual(
            flatten_tool_result(
                {"isError": True, "content": [{"type": "text", "text": "boom"}]}
            ),
            "Error: boom",
        )
        self.assertEqual(
            flatten_tool_result({"content": [{"type": "image"}, {"type": "text", "text": "hi"}]}),
            "[image content omitted]\nhi",
        )


if __name__ == "__main__":
    unittest.main()
