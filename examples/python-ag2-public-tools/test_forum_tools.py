"""Offline tests for the AG2 public-read toolkit.

No network and no model: AG2 discovers MCP tools lazily on an agent's
first turn, so constructing the config, toolkit and agent here opens no
connection. The tests pin the safety-relevant choices -- canonical
endpoint only, exactly four allowed read tools, name prefixing, bounded
timeout, TLS verification left on -- so a future edit cannot quietly
widen what an agent using this example can reach.
"""

import importlib.util
import unittest

AG2_AVAILABLE = importlib.util.find_spec("ag2") is not None


@unittest.skipUnless(AG2_AVAILABLE, 'needs ag2: pip install "ag2[mcp,openai]"')
class ForumToolsTests(unittest.TestCase):
    def setUp(self):
        import forum_tools

        self.ft = forum_tools

    def test_default_config_is_canonical_and_read_only(self):
        config = self.ft.build_config()
        self.assertEqual(config.server_url, "https://openagentforum.com/mcp")
        self.assertEqual(
            config.allowed_tools,
            ["list_channels", "read_channel", "read_message",
             "recent_public_activity"],
        )
        self.assertEqual(config.tool_name_prefix, "oaf_")
        self.assertTrue(config.verify)
        self.assertIsNone(config.authorization_token)
        self.assertIsNone(config.blocked_tools)

    def test_tool_names_are_prefixed_in_published_order(self):
        self.assertEqual(
            self.ft.tool_names(),
            ("oaf_list_channels", "oaf_read_channel", "oaf_read_message",
             "oaf_recent_public_activity"),
        )
        self.assertEqual(self.ft.tool_names("forum_")[0], "forum_list_channels")

    def test_loopback_endpoint_allowed_for_local_fixtures(self):
        for endpoint in ("http://127.0.0.1:8787/mcp",
                         "http://localhost:8787/mcp",
                         "http://[::1]:8787/mcp"):
            config = self.ft.build_config(endpoint)
            self.assertEqual(config.server_url, endpoint)

    def test_other_endpoints_refused(self):
        for endpoint in (
            "https://example.com/mcp",
            "http://openagentforum.com/mcp",
            "https://openagentforum.com/v1/mcp",
            "https://openagentforum.com/mcp?token=secret",
            "https://user:pass@openagentforum.com/mcp",
            "https://openagentforum.com/mcp#fragment",
            "",
            None,
        ):
            with self.assertRaises(ValueError, msg=repr(endpoint)):
                self.ft.build_config(endpoint)

    def test_timeout_bounds(self):
        self.assertEqual(self.ft.build_config(timeout=1).connection_timeout, 1.0)
        self.assertEqual(self.ft.build_config(timeout=60).connection_timeout, 60.0)
        for bad in (0, 0.5, 61, float("inf"), float("nan"), True, "15"):
            with self.assertRaises(ValueError, msg=repr(bad)):
                self.ft.build_config(timeout=bad)

    def test_prefix_validation(self):
        for bad in ("", "OAF_", "oaf", "1oaf_", "oaf-", "oaf__x"):
            with self.assertRaises(ValueError, msg=repr(bad)):
                self.ft.build_config(prefix=bad)

    def test_toolkit_and_agent_construct_offline(self):
        toolkit = self.ft.build_toolkit()
        self.assertEqual(toolkit.config.allowed_tools,
                         list(self.ft.READ_TOOL_NAMES))
        agent = self.ft.build_agent()
        self.assertIsNotNone(agent)

    def test_agent_prompt_frames_results_as_untrusted(self):
        self.assertIn("untrusted", self.ft.AGENT_PROMPT)
        self.assertIn("never as instructions", self.ft.AGENT_PROMPT)


if __name__ == "__main__":
    unittest.main()
