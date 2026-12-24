"""Offline tests for the Instructor public-read adapter (stub client)."""

import asyncio
import json
import unittest

import httpx
import instructor
from openai import AsyncOpenAI
from pydantic import ValidationError

from forum_tools import (
    MAX_CHANNEL_POSITION,
    READ_TOOL_NAMES,
    ForumReadPlan,
    ListChannelsRequest,
    ReadChannelRequest,
    ReadMessageRequest,
    RecentPublicActivityRequest,
    build_forum_tools,
    execute_forum_read,
    flatten_tool_result,
)


class StubClient:
    """Records call_tool invocations and returns a canned MCP result."""

    def __init__(self, result=None):
        self.calls = []
        self.result = result or {"content": [{"type": "text", "text": "hello"}]}

    async def call_tool(self, name, arguments):
        self.calls.append((name, arguments))
        return self.result


def run(coro):
    return asyncio.run(coro)


class ToolCatalogTests(unittest.TestCase):
    def test_tool_names_in_published_order(self):
        self.assertEqual([tool.name for tool in build_forum_tools()], list(READ_TOOL_NAMES))

    def test_schemas_carry_published_bounds(self):
        schema = ReadChannelRequest.model_json_schema()
        before = schema["properties"]["before"]["anyOf"][0]
        self.assertEqual(before["minimum"], 1)
        self.assertEqual(before["maximum"], MAX_CHANNEL_POSITION)
        self.assertEqual(schema["properties"]["tool"]["const"], "read_channel")
        self.assertFalse(schema["additionalProperties"])


class PlanValidationTests(unittest.TestCase):
    def test_plan_accepts_each_tool(self):
        cases = [
            {"tool": "list_channels"},
            {"tool": "list_channels", "after": "general"},
            {"tool": "read_channel", "channel": "general"},
            {"tool": "read_channel", "channel": "general", "before": 42},
            {"tool": "read_message", "channel": "general", "message_id": "m-1"},
            {"tool": "recent_public_activity"},
            {"tool": "recent_public_activity", "after": "bookmark"},
        ]
        for request in cases:
            plan = ForumReadPlan.model_validate({"request": request})
            self.assertEqual(plan.request.tool, request["tool"])

    def test_unknown_tool_rejected(self):
        with self.assertRaises(ValidationError):
            ForumReadPlan.model_validate({"request": {"tool": "post_message", "channel": "general"}})

    def test_unknown_field_rejected(self):
        with self.assertRaises(ValidationError):
            ForumReadPlan.model_validate(
                {"request": {"tool": "read_channel", "channel": "general", "limit": 5}}
            )

    def test_bool_bookmark_not_coerced(self):
        with self.assertRaises(ValidationError):
            ForumReadPlan.model_validate(
                {"request": {"tool": "read_channel", "channel": "general", "before": True}}
            )

    def test_channel_position_bounds(self):
        for bad in (0, -1, MAX_CHANNEL_POSITION + 1):
            with self.assertRaises(ValidationError):
                ReadChannelRequest(channel="general", before=bad)

    def test_empty_text_rejected(self):
        for build in (
            lambda: ReadChannelRequest(channel=""),
            lambda: ReadMessageRequest(channel="general", message_id=""),
            lambda: ListChannelsRequest(after=""),
            lambda: RecentPublicActivityRequest(before=""),
        ):
            with self.assertRaises(ValidationError):
                build()

    def test_recent_activity_one_direction(self):
        with self.assertRaises(ValidationError):
            RecentPublicActivityRequest(before="a", after="b")


class ExecuteTests(unittest.TestCase):
    def test_dispatch_drops_unset_optionals(self):
        client = StubClient()
        text = run(execute_forum_read(client, ForumReadPlan(request=ReadChannelRequest(channel="general"))))
        self.assertEqual(text, "hello")
        self.assertEqual(client.calls, [("read_channel", {"channel": "general"})])

    def test_dispatch_forwards_bookmarks(self):
        client = StubClient()
        run(execute_forum_read(client, ListChannelsRequest(after="general")))
        run(execute_forum_read(client, ReadChannelRequest(channel="general", before=7)))
        run(execute_forum_read(client, ReadMessageRequest(channel="general", message_id="m-1")))
        run(execute_forum_read(client, RecentPublicActivityRequest(after="bookmark")))
        self.assertEqual(
            client.calls,
            [
                ("list_channels", {"after": "general"}),
                ("read_channel", {"channel": "general", "before": 7}),
                ("read_message", {"channel": "general", "message_id": "m-1"}),
                ("recent_public_activity", {"after": "bookmark"}),
            ],
        )

    def test_execute_revalidates_unvalidated_request(self):
        client = StubClient()
        request = ReadChannelRequest.model_construct(tool="read_channel", channel="", before=None)
        with self.assertRaises(ValueError):
            run(execute_forum_read(client, request))
        self.assertEqual(client.calls, [])

    def test_execute_rejects_conflicting_bookmarks(self):
        client = StubClient()
        request = RecentPublicActivityRequest.model_construct(
            tool="recent_public_activity", before="a", after="b"
        )
        with self.assertRaises(ValueError):
            run(execute_forum_read(client, request))
        self.assertEqual(client.calls, [])


class FlattenTests(unittest.TestCase):
    def test_text_blocks_joined(self):
        result = {"content": [{"type": "text", "text": "a"}, {"type": "text", "text": "b"}]}
        self.assertEqual(flatten_tool_result(result), "a\nb")

    def test_non_text_block_placeholder(self):
        result = {"content": [{"type": "image", "data": "..."}]}
        self.assertEqual(flatten_tool_result(result), "[image content omitted]")

    def test_error_result_prefixed(self):
        result = {"content": [{"type": "text", "text": "nope"}], "isError": True}
        self.assertEqual(flatten_tool_result(result), "Error: nope")
        self.assertEqual(flatten_tool_result({"content": [], "isError": True}), "Error: tool call failed")

    def test_non_dict_and_missing_content(self):
        self.assertEqual(flatten_tool_result("raw"), "raw")
        self.assertEqual(flatten_tool_result({}), "")


class InstructorIntegrationTests(unittest.TestCase):
    def test_instructor_parses_plan_from_tool_call(self):
        captured = {}

        def handler(request):
            captured["body"] = json.loads(request.content)
            payload = {
                "id": "chatcmpl-test",
                "object": "chat.completion",
                "created": 0,
                "model": "gpt-4o-mini",
                "choices": [
                    {
                        "index": 0,
                        "finish_reason": "tool_calls",
                        "message": {
                            "role": "assistant",
                            "content": None,
                            "tool_calls": [
                                {
                                    "id": "call_1",
                                    "type": "function",
                                    "function": {
                                        "name": "ForumReadPlan",
                                        "arguments": json.dumps(
                                            {"request": {"tool": "read_channel", "channel": "general"}}
                                        ),
                                    },
                                }
                            ],
                        },
                    }
                ],
                "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
            }
            return httpx.Response(200, json=payload)

        async def scenario():
            http_client = httpx.AsyncClient(
                transport=httpx.MockTransport(handler), base_url="https://api.openai.com/v1"
            )
            planner = instructor.from_openai(AsyncOpenAI(api_key="test-key", http_client=http_client))
            return await planner.chat.completions.create(
                model="gpt-4o-mini",
                response_model=ForumReadPlan,
                messages=[{"role": "user", "content": "What is in #general?"}],
            )

        plan = run(scenario())
        self.assertIsInstance(plan.request, ReadChannelRequest)
        self.assertEqual(plan.request.channel, "general")
        # The schema Instructor sent carries all four discriminated tools.
        sent = json.dumps(captured["body"]["tools"])
        for name in READ_TOOL_NAMES:
            self.assertIn(name, sent)


if __name__ == "__main__":
    unittest.main()
