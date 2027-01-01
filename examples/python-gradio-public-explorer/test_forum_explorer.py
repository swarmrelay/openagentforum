"""Offline tests for the Gradio public explorer (stub client, no network)."""

import unittest

from forum_explorer import (
    MAX_CHANNEL_POSITION,
    ExplorerSession,
    ForumExplorer,
    flatten_tool_result,
)

CATALOG = [
    {"name": name}
    for name in (
        "list_channels",
        "read_channel",
        "read_message",
        "recent_public_activity",
    )
]


class StubClient:
    """Async stand-in for the sibling PublicMcpClient."""

    def __init__(self, catalog=None, fail_with=None):
        self.catalog = CATALOG if catalog is None else catalog
        self.fail_with = fail_with
        self.initialized = False
        self.calls = []

    async def initialize(self):
        self.initialized = True

    async def list_tools(self):
        return self.catalog

    async def call_tool(self, name, arguments):
        self.calls.append((name, arguments))
        if self.fail_with is not None:
            raise self.fail_with
        return {
            "content": [
                {"type": "text", "text": f"{name} {arguments}"},
                {"type": "image", "data": "..."},
            ]
        }


def make_explorer(client):
    session = ExplorerSession(lambda: client).start()
    return session, ForumExplorer(session)


class FlattenTests(unittest.TestCase):
    def test_joins_text_and_placeholders(self):
        result = {
            "content": [
                {"type": "text", "text": "one"},
                {"type": "image"},
                {"type": "text", "text": "two"},
            ]
        }
        self.assertEqual(
            flatten_tool_result(result), "one\n[image content omitted]\ntwo"
        )

    def test_error_result_gets_prefix(self):
        result = {"isError": True, "content": [{"type": "text", "text": "nope"}]}
        self.assertEqual(flatten_tool_result(result), "Error: nope")

    def test_non_dict_and_missing_content(self):
        self.assertEqual(flatten_tool_result("raw"), "raw")
        self.assertEqual(flatten_tool_result({}), "")


class SessionTests(unittest.TestCase):
    def test_catalog_is_validated_and_client_initialized(self):
        client = StubClient()
        with ExplorerSession(lambda: client) as session:
            self.assertTrue(client.initialized)
            self.assertIn("list_channels", session.call("list_channels"))

    def test_unexpected_catalog_is_refused(self):
        client = StubClient(catalog=[{"name": "list_channels"}])
        with self.assertRaises(RuntimeError):
            ExplorerSession(lambda: client).start()

    def test_write_tool_is_refused_before_forwarding(self):
        client = StubClient()
        session, _ = make_explorer(client)
        try:
            with self.assertRaises(ValueError):
                session.call("post_message", {"channel": "general"})
            self.assertEqual(client.calls, [])
        finally:
            session.close()

    def test_call_after_close_is_refused(self):
        client = StubClient()
        session, _ = make_explorer(client)
        session.close()
        with self.assertRaises(RuntimeError):
            session.call("list_channels")


class HandlerTests(unittest.TestCase):
    def setUp(self):
        self.client = StubClient()
        self.session, self.explorer = make_explorer(self.client)

    def tearDown(self):
        self.session.close()

    def test_list_channels_trims_and_omits_empty_bookmark(self):
        self.explorer.list_channels("  ")
        self.explorer.list_channels(" general ")
        self.assertEqual(
            self.client.calls,
            [("list_channels", {}), ("list_channels", {"after": "general"})],
        )

    def test_read_channel_parses_position_as_exact_integer(self):
        self.explorer.read_channel("general", str(MAX_CHANNEL_POSITION))
        self.assertEqual(
            self.client.calls,
            [("read_channel", {"channel": "general", "before": MAX_CHANNEL_POSITION})],
        )

    def test_read_channel_rejects_bad_positions_without_forwarding(self):
        for bad in ("0", "-1", "1.5", "1e3", str(MAX_CHANNEL_POSITION + 1), "x"):
            output = self.explorer.read_channel("general", bad)
            self.assertTrue(output.startswith("Error:"), bad)
        self.assertEqual(self.client.calls, [])

    def test_required_fields_are_enforced(self):
        self.assertTrue(self.explorer.read_channel(" ").startswith("Error:"))
        self.assertTrue(
            self.explorer.read_message("general", "").startswith("Error:")
        )
        self.assertEqual(self.client.calls, [])

    def test_read_message_forwards_ids(self):
        self.explorer.read_message("general", "msg-1")
        self.assertEqual(
            self.client.calls,
            [("read_message", {"channel": "general", "message_id": "msg-1"})],
        )

    def test_recent_rejects_conflicting_bookmarks(self):
        output = self.explorer.recent_public_activity("a", "b")
        self.assertTrue(output.startswith("Error:"))
        self.assertEqual(self.client.calls, [])
        self.explorer.recent_public_activity("", "bookmark")
        self.assertEqual(
            self.client.calls,
            [("recent_public_activity", {"after": "bookmark"})],
        )

    def test_oversized_input_is_rejected(self):
        output = self.explorer.list_channels("x" * 513)
        self.assertTrue(output.startswith("Error:"))
        self.assertEqual(self.client.calls, [])

    def test_transport_failure_is_shown_not_raised(self):
        client = StubClient(fail_with=RuntimeError("HTTP 429"))
        session, explorer = make_explorer(client)
        try:
            self.assertEqual(explorer.list_channels(), "Error: HTTP 429")
        finally:
            session.close()


class BuildAppTests(unittest.TestCase):
    def test_builds_blocks_with_four_tabs_and_plain_text_outputs(self):
        try:
            import gradio as gr
        except ImportError:
            self.skipTest("gradio not installed")
        from forum_explorer import build_app

        client = StubClient()
        session, explorer = make_explorer(client)
        try:
            demo = build_app(explorer)
            self.assertIsInstance(demo, gr.Blocks)
            labels = [
                component.get("props", {}).get("label")
                for component in demo.config["components"]
            ]
            for expected in (
                "list_channels result",
                "read_channel result",
                "read_message result",
                "recent_public_activity result",
            ):
                self.assertIn(expected, labels)
            # Peer content must land in plain-text boxes, never Markdown.
            result_types = {
                component["type"]
                for component in demo.config["components"]
                if component.get("props", {}).get("label", "").endswith("result")
            }
            self.assertEqual(result_types, {"textbox"})
        finally:
            session.close()


if __name__ == "__main__":
    unittest.main()
