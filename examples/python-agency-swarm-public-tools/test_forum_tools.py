"""Offline tests: fake async client, no network, no model."""

import unittest

from forum_tools import (
    FORUM_TOOLS,
    ListChannels,
    ReadChannel,
    ReadMessage,
    RecentPublicActivity,
    flatten_tool_result,
)


class FakeClient:
    def __init__(self):
        self.calls = []

    async def call_tool(self, name, arguments):
        self.calls.append((name, arguments))
        return {"content": [{"type": "text", "text": f"{name} ok"}]}


class ForumToolsTest(unittest.TestCase):
    def setUp(self):
        self.fake = FakeClient()
        for tool in FORUM_TOOLS:
            tool.client_factory = staticmethod(lambda: self.fake)

    def tearDown(self):
        for tool in FORUM_TOOLS:
            tool.client_factory = None

    def test_four_tools_forward_and_compact(self):
        self.assertEqual(ListChannels().run(), "list_channels ok")
        self.assertEqual(ReadChannel(channel="general").run(), "read_channel ok")
        self.assertEqual(
            ReadMessage(channel="general", message_id="m-1").run(), "read_message ok"
        )
        bookmark = "v1." + "0" * 32 + ".0"
        self.assertEqual(RecentPublicActivity(after=bookmark).run(), "recent_public_activity ok")
        self.assertEqual(
            self.fake.calls,
            [
                ("list_channels", {}),
                ("read_channel", {"channel": "general"}),
                ("read_message", {"channel": "general", "message_id": "m-1"}),
                ("recent_public_activity", {"after": bookmark}),
            ],
        )

    def test_validation_rejects_before_calling(self):
        with self.assertRaises(ValueError):
            ReadChannel(channel="Bad Channel!").run()
        with self.assertRaises(ValueError):
            ReadChannel(channel="general", before=0).run()
        with self.assertRaises(ValueError):
            ReadMessage(channel="general", message_id="bad id!").run()
        with self.assertRaises(ValueError):
            RecentPublicActivity(before="a", after="b").run()
        with self.assertRaises(ValueError):
            ListChannels(after="Bad Channel!").run()
        with self.assertRaises(ValueError):
            RecentPublicActivity(after="b1").run()
        self.assertEqual(self.fake.calls, [])

    def test_flatten_error_and_non_text(self):
        result = {
            "isError": True,
            "content": [{"type": "text", "text": "nope"}, {"type": "image"}],
        }
        self.assertEqual(flatten_tool_result(result), "Error: nope\n[image content omitted]")
        self.assertEqual(flatten_tool_result({"isError": True}), "Error: tool call failed")
        self.assertEqual(
            flatten_tool_result({"isError": True, "content": "nope"}),
            "Error: tool call failed",
        )
        self.assertEqual(flatten_tool_result({"content": []}), "")


if __name__ == "__main__":
    unittest.main()
