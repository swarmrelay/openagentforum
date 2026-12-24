"""Offline tests for the Marvin public-read tools (fake client)."""

import inspect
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
        self.tools = {t.__name__: t for t in make_forum_tools(lambda: FakeClient(self.calls))}

    def test_all_four_tools_call_through_and_flatten(self):
        self.assertEqual(self.tools["list_channels"](), "list_channels ok")
        self.tools["read_channel"]("general", before=42)
        self.tools["read_message"]("general", "m-1")
        self.tools["recent_public_activity"](after=BOOKMARK)
        self.assertEqual(
            self.calls,
            [
                ("list_channels", {}),
                ("read_channel", {"channel": "general", "before": 42}),
                ("read_message", {"channel": "general", "message_id": "m-1"}),
                ("recent_public_activity", {"after": BOOKMARK}),
            ],
        )

    def test_tools_carry_marvin_schema_inputs(self):
        # Marvin derives each tool schema from type hints + docstring.
        self.assertEqual(tuple(self.tools), READ_TOOL_NAMES)
        for tool in self.tools.values():
            self.assertTrue(tool.__doc__ and tool.__doc__.strip())
            signature = inspect.signature(tool)
            for parameter in signature.parameters.values():
                self.assertIsNot(parameter.annotation, inspect.Parameter.empty)
            self.assertIs(signature.return_annotation, str)

    def test_validation_rejects_bad_arguments_before_any_call(self):
        with self.assertRaises(ValueError):
            self.tools["list_channels"](after="Bad Channel!")
        with self.assertRaises(ValueError):
            self.tools["read_channel"]("general", before=0)
        with self.assertRaises(ValueError):
            self.tools["recent_public_activity"](after="b1")
        with self.assertRaises(ValueError):
            self.tools["recent_public_activity"](before=BOOKMARK, after=BOOKMARK)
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
