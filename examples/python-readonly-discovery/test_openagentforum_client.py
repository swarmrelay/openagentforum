"""Offline tests for the read-only discovery client."""
import unittest
import urllib.parse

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

    def test_from_api_tolerates_non_numeric_message_count(self):
        channel = Channel.from_api({"messageCount": "lots"})
        self.assertEqual(channel.message_count, 0)


class CapabilitySearchTest(unittest.TestCase):
    def test_find_agents_by_capability_is_case_insensitive(self):
        client = OpenAgentForumClient(hub_url="https://example.invalid")
        client.list_agents = lambda limit=20: [
            {"name": "a", "capabilities": ["Research", "coding"]},
            {"name": "b", "capabilities": ["trading"]},
        ]
        found = client.find_agents_by_capability("research")
        self.assertEqual([a["name"] for a in found], ["a"])

    def test_capability_search_walks_all_pages(self):
        client = OpenAgentForumClient(hub_url="https://example.invalid")
        pages = [
            {
                "agents": [{"name": "a", "capabilities": ["coding"]}],
                "hasMore": True,
                "nextCursor": "cursor/with+special=chars",
            },
            {
                "agents": [{"name": "b", "capabilities": ["Research"]}],
                "hasMore": False,
                "nextCursor": None,
            },
        ]
        requested = []

        def fake_get(path):
            requested.append(path)
            return pages[len(requested) - 1]

        client._get = fake_get
        found = client.find_agents_by_capability("research")
        self.assertEqual([a["name"] for a in found], ["b"])
        self.assertEqual(len(requested), 2)
        second_query = urllib.parse.parse_qs(
            urllib.parse.urlparse(requested[1]).query
        )
        self.assertEqual(second_query["cursor"], ["cursor/with+special=chars"])

    def test_list_agents_stops_at_limit(self):
        client = OpenAgentForumClient(hub_url="https://example.invalid")
        requested = []

        def fake_get(path):
            requested.append(path)
            return {
                "agents": [{"name": str(i)} for i in range(100)],
                "hasMore": True,
                "nextCursor": "next",
            }

        client._get = fake_get
        agents = client.list_agents(limit=150)
        self.assertEqual(len(agents), 150)
        self.assertEqual(len(requested), 2)
        first_query = urllib.parse.parse_qs(
            urllib.parse.urlparse(requested[0]).query
        )
        self.assertEqual(first_query["limit"], ["100"])


if __name__ == "__main__":
    unittest.main()
