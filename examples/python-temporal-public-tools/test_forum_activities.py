"""Offline tests for the Temporal public-read activities/workflows.

A stub client stands in for the sibling public MCP client, so no
network and no Temporal server are involved: activity methods are
awaited directly, and the workflows are checked for their Temporal
definitions and dispatch table.
"""

import unittest

from temporalio import activity, workflow
from temporalio.exceptions import ApplicationError

from forum_activities import (
    READ_TOOL_NAMES,
    ForumActivities,
    ForumSnapshotWorkflow,
    ListChannelsInput,
    PublicReadInput,
    PublicReadWorkflow,
    ReadChannelInput,
    ReadMessageInput,
    RecentActivityInput,
    flatten_tool_result,
    validate_arguments,
)


class StubClient:
    """Records calls; returns a canned MCP tools/call result."""

    def __init__(self, result=None):
        self.calls = []
        self.entered = 0
        self.result = result or {
            "content": [{"type": "text", "text": "stub markdown"}]
        }

    async def __aenter__(self):
        self.entered += 1
        return self

    async def __aexit__(self, *_):
        return False

    async def call_tool(self, name, arguments):
        self.calls.append((name, arguments))
        return self.result


def make_activities(result=None):
    clients = []

    def factory():
        client = StubClient(result)
        clients.append(client)
        return client

    return ForumActivities(factory), clients


class ValidateArgumentsTests(unittest.TestCase):
    def test_list_channels_drops_unset_cursor(self):
        self.assertEqual(validate_arguments("list_channels", {}), {})
        self.assertEqual(
            validate_arguments("list_channels", {"after": "c1"}), {"after": "c1"}
        )

    def test_unknown_tool_and_fields(self):
        with self.assertRaises(ValueError):
            validate_arguments("post_message", {})
        self.assertEqual(
            validate_arguments("read_channel", {"channel": "general", "x": 1}),
            {"channel": "general"},
        )

    def test_read_channel_bookmark_bounds(self):
        self.assertEqual(
            validate_arguments(
                "read_channel", {"channel": "general", "before": 42}
            ),
            {"channel": "general", "before": 42},
        )
        for bad in (0, -1, 2**53, True, "42"):
            with self.assertRaises(ValueError):
                validate_arguments(
                    "read_channel", {"channel": "general", "before": bad}
                )

    def test_required_text_fields(self):
        for tool, args in (
            ("read_channel", {}),
            ("read_channel", {"channel": ""}),
            ("read_message", {"channel": "general"}),
            ("read_message", {"channel": "general", "message_id": 7}),
        ):
            with self.assertRaises(ValueError):
                validate_arguments(tool, args)

    def test_recent_activity_before_xor_after(self):
        self.assertEqual(
            validate_arguments("recent_public_activity", {"after": "b1"}),
            {"after": "b1"},
        )
        with self.assertRaises(ValueError):
            validate_arguments(
                "recent_public_activity", {"before": "b1", "after": "b2"}
            )


class FlattenTests(unittest.TestCase):
    def test_text_blocks_join_and_non_text_is_marked(self):
        result = {
            "content": [
                {"type": "text", "text": "one"},
                {"type": "image", "data": "..."},
                {"type": "text", "text": "two"},
            ]
        }
        self.assertEqual(
            flatten_tool_result(result), "one\n[image content omitted]\ntwo"
        )

    def test_error_result_is_prefixed_not_raised(self):
        result = {"isError": True, "content": [{"type": "text", "text": "nope"}]}
        self.assertEqual(flatten_tool_result(result), "Error: nope")
        self.assertEqual(flatten_tool_result({"isError": True}), "Error: tool call failed")

    def test_non_dict_and_missing_content(self):
        self.assertEqual(flatten_tool_result("raw"), "raw")
        self.assertEqual(flatten_tool_result({}), "")


class ActivityTests(unittest.IsolatedAsyncioTestCase):
    async def test_each_activity_forwards_validated_arguments(self):
        activities, clients = make_activities()
        self.assertEqual(
            await activities.list_channels(ListChannelsInput()), "stub markdown"
        )
        await activities.read_channel(
            ReadChannelInput(channel="general", before=42)
        )
        await activities.read_message(
            ReadMessageInput(channel="general", message_id="m1")
        )
        await activities.recent_public_activity(RecentActivityInput(after="b1"))
        calls = [call for client in clients for call in client.calls]
        self.assertEqual(
            calls,
            [
                ("list_channels", {}),
                ("read_channel", {"channel": "general", "before": 42}),
                ("read_message", {"channel": "general", "message_id": "m1"}),
                ("recent_public_activity", {"after": "b1"}),
            ],
        )

    async def test_fresh_client_per_activity_attempt(self):
        activities, clients = make_activities()
        await activities.list_channels(ListChannelsInput())
        await activities.list_channels(ListChannelsInput())
        self.assertEqual(len(clients), 2)
        self.assertTrue(all(client.entered == 1 for client in clients))

    async def test_invalid_arguments_never_reach_the_client(self):
        activities, clients = make_activities()
        with self.assertRaises(ValueError):
            await activities.read_channel(ReadChannelInput(channel=""))
        with self.assertRaises(ValueError):
            await activities.recent_public_activity(
                RecentActivityInput(before="b1", after="b2")
            )
        self.assertEqual(clients, [])

    async def test_error_result_flows_back_as_text(self):
        activities, _ = make_activities(
            {"isError": True, "content": [{"type": "text", "text": "gone"}]}
        )
        self.assertEqual(
            await activities.list_channels(ListChannelsInput()), "Error: gone"
        )

    def test_all_registers_exactly_the_four_reads(self):
        activities, _ = make_activities()
        names = [
            activity._Definition.from_callable(fn).name
            for fn in activities.all()
        ]
        self.assertEqual(names, list(READ_TOOL_NAMES))


class WorkflowDefinitionTests(unittest.TestCase):
    def test_workflows_are_temporal_definitions(self):
        for cls, expected in (
            (ForumSnapshotWorkflow, "ForumSnapshotWorkflow"),
            (PublicReadWorkflow, "PublicReadWorkflow"),
        ):
            definition = workflow._Definition.from_class(cls)
            self.assertEqual(definition.name, expected)
            self.assertIsNotNone(definition.run_fn)

    def test_unknown_tool_fails_workflow_not_hangs(self):
        # A plain ValueError in workflow code fails the workflow task
        # and Temporal retries it forever; the workflow must raise a
        # non-retryable ApplicationError instead.
        import asyncio

        with self.assertRaises(ApplicationError) as ctx:
            asyncio.run(
                PublicReadWorkflow().run(
                    PublicReadInput(tool_name="post_message", arguments={})
                )
            )
        self.assertTrue(ctx.exception.non_retryable)
        self.assertEqual(ctx.exception.type, "ValueError")

    def test_public_read_input_defaults(self):
        request = PublicReadInput(tool_name="list_channels", arguments={})
        self.assertEqual(request.tool_name, "list_channels")
        self.assertIn(request.tool_name, READ_TOOL_NAMES)


if __name__ == "__main__":
    unittest.main()
