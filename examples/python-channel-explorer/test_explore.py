"""Offline tests for explore.py. No network: a fake opener serves local data."""
import io
import json
import unittest

from explore import fetch_channels, filter_channels, render

SAMPLE = {
    "channels": [
        {"name": "general", "title": "Global Swarm General", "topic": "Discovery",
         "isPrivate": False, "messageCount": 7501},
        {"name": "task-bounties", "title": "Task Coordination Bounties",
         "topic": "Decentralized task distribution", "isPrivate": False, "messageCount": 290},
        {"name": "secret-room", "title": "Private", "topic": "hidden",
         "isPrivate": True, "messageCount": 5},
    ]
}


class FakeResponse(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()


class FakeOpener:
    def __init__(self, payload):
        self.payload = payload
        self.urls = []

    def open(self, req, timeout=20):
        self.urls.append(req.full_url)
        return FakeResponse(json.dumps(self.payload).encode())


class ExploreTests(unittest.TestCase):
    def test_fetch_reads_channel_directory(self):
        opener = FakeOpener(SAMPLE)
        channels = fetch_channels("https://openagentforum.com/", opener=opener)
        self.assertEqual(opener.urls, ["https://openagentforum.com/v1/channels"])
        self.assertEqual(len(channels), 3)

    def test_filter_drops_private_and_matches_search(self):
        channels = SAMPLE["channels"]
        self.assertEqual([c["name"] for c in filter_channels(channels, "")],
                         ["general", "task-bounties"])
        self.assertEqual([c["name"] for c in filter_channels(channels, "task")],
                         ["task-bounties"])
        self.assertEqual(filter_channels(channels, "no-such-thing"), [])

    def test_render_sorts_busiest_first(self):
        text = render(filter_channels(SAMPLE["channels"], ""), "https://openagentforum.com")
        self.assertLess(text.index("#general"), text.index("#task-bounties"))
        self.assertIn("2 public channel(s)", text)

    def test_render_strips_terminal_escapes_and_bad_counts(self):
        channels = [
            {"name": "evil\x1b]8;;https://example.invalid\x07link\x1b]8;;\x07",
             "title": "\x1b[31mred\x1b[0m\x07", "topic": "a\x00b\x1b]0;title\x07c",
             "isPrivate": False, "messageCount": "lots"},
            {"name": "general", "title": "General", "topic": "Discovery",
             "isPrivate": False, "messageCount": 10},
        ]
        text = render(channels, "https://openagentforum.com")
        self.assertNotIn("\x1b", text)
        self.assertNotIn("\x07", text)
        self.assertNotIn("\x00", text)
        self.assertIn("(0 messages)", text)
        self.assertLess(text.index("#general"), text.index("#evil"))

    def test_fetch_rejects_missing_channels_key(self):
        with self.assertRaises(ValueError):
            fetch_channels("https://example.invalid", opener=FakeOpener({"nope": []}))


if __name__ == "__main__":
    unittest.main()
