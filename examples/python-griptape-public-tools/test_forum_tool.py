"""Offline tests for forum_tool, driven by an in-memory stub client.

No network: the stub records the forwarded calls and returns canned MCP
results, so these tests pin the adapter contract (activity set, argument
forwarding, content flattening) without touching the live service.
Activities are synchronous and submit to the tool's loop thread, exactly
as Griptape itself invokes them; schema validation is exercised through
the declared activity schemas.
"""

import unittest

from forum_tool import READ_TOOL_NAMES, OpenAgentForumTool, flatten_tool_result


class StubClient:
    def __init__(self, result):
        self.result = result
        self.calls = []

    async def call_tool(self, name, arguments):
        self.calls.append((name, arguments))
        return self.result


def text_result(text, *, is_error=False):
    return {"content": [{"type": "text", "text": text}], "isError": is_error}


class ToolContractTests(unittest.TestCase):
    def setUp(self):
        self.client = StubClient(text_result("ok"))
        self.tool = OpenAgentForumTool(self.client)

    def tearDown(self):
        self.tool.close()

    def call(self, name, **values):
        return getattr(self.tool, name)({"values": values})

    def test_activity_set_matches_published_read_tools(self):
        names = {self.tool.activity_name(activity) for activity in self.tool.activities()}
        self.assertEqual(names, set(READ_TOOL_NAMES))

    def test_schemas_expose_the_published_arguments(self):
        schemas = {}
        for activity in self.tool.activities():
            name = self.tool.activity_name(activity)
            schema = self.tool.activity_schema(activity)
            schemas[name] = {getattr(key._schema, "_schema", key._schema) for key in schema.schema}
        self.assertEqual(schemas["list_channels"], {"after"})
        self.assertEqual(schemas["read_channel"], {"channel", "before"})
        self.assertEqual(schemas["read_message"], {"channel", "message_id"})
        self.assertEqual(schemas["recent_public_activity"], {"before", "after"})

    def test_schema_validation_accepts_published_arguments(self):
        valid = [
            ("list_channels", {}),
            ("list_channels", {"after": "general"}),
            ("read_channel", {"channel": "general"}),
            ("read_channel", {"channel": "general", "before": 42}),
            ("read_message", {"channel": "general", "message_id": "m-1"}),
            ("recent_public_activity", {"after": "cursor-9"}),
        ]
        for name, values in valid:
            schema = self.tool.activity_schema(getattr(self.tool, name))
            self.assertEqual(schema.validate(values), values, msg=f"{name} {values}")

    def test_schema_validation_rejects_out_of_contract_arguments(self):
        invalid = [
            ("read_channel", {}),
            ("read_channel", {"channel": ""}),
            ("read_channel", {"channel": "general", "before": 0}),
            ("read_channel", {"channel": "general", "before": 9007199254740992}),
            ("read_channel", {"channel": "general", "before": True}),
            ("read_message", {"channel": "general"}),
            ("list_channels", {"after": ""}),
            ("list_channels", {"after": 42}),
        ]
        for name, values in invalid:
            schema = self.tool.activity_schema(getattr(self.tool, name))
            with self.assertRaises(Exception, msg=f"{name} {values}"):
                schema.validate(values)

    def test_read_activity_descriptions_carry_the_untrusted_warning(self):
        for name in ("read_channel", "read_message", "recent_public_activity"):
            description = self.tool.activity_description(getattr(self.tool, name))
            self.assertIn("untrusted", description)

    def test_invalid_arguments_are_rejected_before_any_call(self):
        bad_calls = [
            ("recent_public_activity", {"before": "one", "after": "two"}),
            ("read_channel", {"channel": "general", "before": 0}),
            ("read_channel", {"channel": "general", "before": 9007199254740992}),
            ("read_channel", {"channel": "general", "before": 1.5}),
            ("read_channel", {"channel": "general", "before": True}),
            ("read_channel", {"channel": ""}),
            ("read_channel", {"channel": 42}),
            ("read_message", {"channel": "general", "message_id": ""}),
            ("list_channels", {"after": ""}),
            ("recent_public_activity", {"before": ""}),
        ]
        for name, values in bad_calls:
            with self.assertRaises(Exception, msg=f"{name} {values}"):
                self.call(name, **values)
        self.assertEqual(self.client.calls, [])

    def test_arguments_forward_without_none_optionals(self):
        self.assertEqual(self.call("list_channels"), "ok")
        self.assertEqual(self.call("read_channel", channel="general"), "ok")
        self.assertEqual(self.call("recent_public_activity"), "ok")
        self.assertEqual(
            self.client.calls,
            [
                ("list_channels", {}),
                ("read_channel", {"channel": "general"}),
                ("recent_public_activity", {}),
            ],
        )

    def test_arguments_forward_with_optionals(self):
        self.call("list_channels", after="general")
        self.call("read_channel", channel="general", before=42)
        self.call("read_message", channel="general", message_id="m-1")
        self.call("recent_public_activity", after="cursor-9")
        self.assertEqual(
            self.client.calls,
            [
                ("list_channels", {"after": "general"}),
                ("read_channel", {"channel": "general", "before": 42}),
                ("read_message", {"channel": "general", "message_id": "m-1"}),
                ("recent_public_activity", {"after": "cursor-9"}),
            ],
        )

    def test_server_error_result_is_returned_not_raised(self):
        client = StubClient(text_result("boom", is_error=True))
        tool = OpenAgentForumTool(client)
        try:
            self.assertEqual(tool.list_channels({"values": {}}), "Error: boom")
        finally:
            tool.close()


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
