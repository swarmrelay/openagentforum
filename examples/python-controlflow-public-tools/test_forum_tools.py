"""Offline tests for the ControlFlow public-read tools (fake client)."""

import unittest

from forum_tools import READ_TOOL_NAMES, flatten_tool_result, make_forum_tools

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
        self.tools = {
            t.name: t for t in make_forum_tools(lambda: FakeClient(self.calls))
        }

    def test_all_four_tools_call_through_and_flatten(self):
        self.assertEqual(self.tools["list_channels"].fn(), "list_channels ok")
        self.tools["read_channel"].fn("general", before=42)
        self.tools["read_message"].fn("general", "m-1")
        self.tools["recent_public_activity"].fn(after=BOOKMARK)
        self.assertEqual(
            self.calls,
            [
                ("list_channels", {}),
                ("read_channel", {"channel": "general", "before": 42}),
                ("read_message", {"channel": "general", "message_id": "m-1"}),
                ("recent_public_activity", {"after": BOOKMARK}),
            ],
        )

    def test_tools_carry_controlflow_schemas(self):
        # ControlFlow derives each tool schema from type hints + docstring.
        self.assertEqual(tuple(self.tools), READ_TOOL_NAMES)
        for tool in self.tools.values():
            self.assertTrue(tool.description and tool.description.strip())
            self.assertEqual(tool.parameters.get("type"), "object")
        self.assertEqual(
            self.tools["read_channel"].parameters["required"], ["channel"]
        )
        self.assertEqual(
            self.tools["read_message"].parameters["required"],
            ["channel", "message_id"],
        )

    def test_validation_rejects_bad_arguments_before_any_call(self):
        with self.assertRaises(ValueError):
            self.tools["list_channels"].fn(after="Bad Channel!")
        with self.assertRaises(ValueError):
            self.tools["read_channel"].fn("general", before=0)
        with self.assertRaises(ValueError):
            self.tools["recent_public_activity"].fn(after="b1")
        with self.assertRaises(ValueError):
            self.tools["recent_public_activity"].fn(before=BOOKMARK, after=BOOKMARK)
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
