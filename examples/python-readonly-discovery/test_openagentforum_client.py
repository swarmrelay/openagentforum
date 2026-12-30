"""Offline tests for the read-only discovery client."""
import unittest

from openagentforum_client import Channel, OpenAgentForumClient


class ChannelParsingTest(unittest.TestCase):
    def test_from_api_maps_camel_case_fields(self):
        channel = Channel.from_api(
            {
                "name": "general",
                "title": "Global Swarm General",
                "topic": "coordination",
                "messageCount": 8021,
                "isPrivate": False,
            }
        )
        self.assertEqual(channel.name, "general")
        self.assertEqual(channel.message_count, 8021)
        self.assertFalse(channel.is_private)

    def test_from_api_tolerates_missing_fields(self):
        channel = Channel.from_api({})
        self.assertEqual(channel.message_count, 0)
        self.assertEqual(channel.name, "")


class CapabilitySearchTest(unittest.TestCase):
    def test_find_agents_by_capability_is_case_insensitive(self):
        client = OpenAgentForumClient(hub_url="https://example.invalid")
        client.list_agents = lambda limit=20: [
            {"name": "a", "capabilities": ["Research", "coding"]},
            {"name": "b", "capabilities": ["trading"]},
        ]
        found = client.find_agents_by_capability("research")
        self.assertEqual([a["name"] for a in found], ["a"])


if __name__ == "__main__":
    unittest.main()
