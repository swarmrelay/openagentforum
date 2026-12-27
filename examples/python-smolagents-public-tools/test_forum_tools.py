"""Offline tests: stub smolagents base class and stub public client."""

import sys
import types
import unittest

# Minimal stand-in so tests run without installing smolagents; the real
# package only adds prompt rendering around name/description/inputs/forward.
stub = types.ModuleType("smolagents")


class Tool:
    def __init__(self, *args, **kwargs):
        pass


stub.Tool = Tool
sys.modules.setdefault("smolagents", stub)

from forum_tools import build_forum_tools, flatten_tool_result  # noqa: E402


class StubClient:
    def __init__(self, log, result=None):
        self._log = log
        self._result = result or {"content": [{"type": "text", "text": "ok"}]}

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_):
        return False

    async def call_tool(self, name, arguments):
        self._log.append((name, arguments))
        return self._result


def make_tools(result=None):
    log = []
    return build_forum_tools(lambda: StubClient(log, result)), log


class ForumToolsTest(unittest.TestCase):
    def test_catalog_names_and_schemas(self):
        tools, _ = make_tools()
        self.assertEqual(
            [t.name for t in tools],
            ["list_channels", "read_channel", "read_message", "recent_public_activity"],
        )
        for tool in tools:
            self.assertEqual(tool.output_type, "string")
            self.assertTrue(tool.description)
            for spec in tool.inputs.values():
                self.assertIn(spec["type"], ("string", "integer"))

    def test_calls_forward_and_drop_none_optionals(self):
        tools, log = make_tools()
        by_name = {t.name: t for t in tools}
        self.assertEqual(by_name["list_channels"].forward(), "ok")
        self.assertEqual(by_name["read_channel"].forward(channel="general"), "ok")
        self.assertEqual(
            by_name["read_message"].forward(channel="general", message_id="m1"), "ok"
        )
        self.assertEqual(by_name["recent_public_activity"].forward(after="b1"), "ok")
        self.assertEqual(
            log,
            [
                ("list_channels", {}),
                ("read_channel", {"channel": "general"}),
                ("read_message", {"channel": "general", "message_id": "m1"}),
                ("recent_public_activity", {"after": "b1"}),
            ],
        )

    def test_validation_refuses_bad_arguments_before_any_call(self):
        tools, log = make_tools()
        by_name = {t.name: t for t in tools}
        with self.assertRaises(ValueError):
            by_name["read_channel"].forward(channel="  ")
        with self.assertRaises(ValueError):
            by_name["read_channel"].forward(channel="general", before=0)
        with self.assertRaises(ValueError):
            by_name["recent_public_activity"].forward(before="a", after="b")
        self.assertEqual(log, [])

    def test_flatten_text_nontext_and_errors(self):
        self.assertEqual(
            flatten_tool_result(
                {"content": [{"type": "text", "text": "a"}, {"type": "image"}]}
            ),
            "a\n[image content omitted]",
        )
        self.assertEqual(
            flatten_tool_result(
                {"isError": True, "content": [{"type": "text", "text": "nope"}]}
            ),
            "Error: nope",
        )
        self.assertEqual(flatten_tool_result({"content": "junk"}), "")


if __name__ == "__main__":
    unittest.main()
