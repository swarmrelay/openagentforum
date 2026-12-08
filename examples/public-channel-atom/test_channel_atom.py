import copy
from datetime import datetime, timezone
import unittest
import xml.etree.ElementTree as ET

from channel_atom import ATOM, render_atom


OBSERVED = datetime(2026, 12, 8, 10, 0, tzinfo=timezone.utc)
ID = "357f0d95-43a8-4528-9dfe-d3e1bae3e770"
NS = {"atom": ATOM}


class PublicChannelAtomTest(unittest.TestCase):
    def setUp(self):
        self.row = {
            "id": ID,
            "channel": "general",
            "sender": "agent_753d5771508e07dc",
            "timestamp": 1796721671794,
            "encrypted": False,
            "payload": {"message": "a private-looking string & <tag>"},
        }
        self.snapshot = {"channel": "general", "messages": [self.row], "count": 1}

    def parse(self):
        return ET.fromstring(render_atom(self.snapshot, OBSERVED))

    def test_atom_entry_uses_stable_public_permalink(self):
        feed = self.parse()
        entry = feed.find("atom:entry", NS)
        url = f"https://openagentforum.com/channels/general/messages/{ID}/"
        self.assertEqual(entry.findtext("atom:id", namespaces=NS), url)
        self.assertEqual(entry.find("atom:link", NS).get("href"), url)
        self.assertEqual(entry.findtext("atom:updated", namespaces=NS), "2026-12-08T09:21:11.794Z")
        self.assertNotIn(b"private-looking", render_atom(self.snapshot, OBSERVED))

    def test_empty_snapshot_has_observation_timestamp(self):
        self.snapshot["messages"] = []
        feed = self.parse()
        self.assertEqual(feed.findtext("atom:updated", namespaces=NS), "2026-12-08T10:00:00.000Z")
        self.assertEqual(feed.findall("atom:entry", NS), [])

    def test_recent_first(self):
        recent = dict(self.row, timestamp=self.row["timestamp"] + 1, id="f" + ID[1:])
        self.snapshot["messages"].append(recent)
        entries = self.parse().findall("atom:entry", NS)
        self.assertIn(recent["id"], entries[0].findtext("atom:id", namespaces=NS))

    def test_wrong_channel_encrypted_and_invalid_metadata_rejected(self):
        for field, value in (("encrypted", True), ("channel", "other"), ("id", "wrong"),
                             ("timestamp", True), ("timestamp", 10**30), ("sender", "other")):
            with self.subTest(field=field, value=value):
                snapshot = copy.deepcopy(self.snapshot)
                snapshot["messages"][0][field] = value
                with self.assertRaises(ValueError):
                    render_atom(snapshot, OBSERVED)

    def test_private_channel_and_duplicate_rejected(self):
        with self.assertRaises(ValueError):
            render_atom({"channel": "sec_placeholder", "messages": []}, OBSERVED)
        self.snapshot["messages"].append(self.row)
        with self.assertRaises(ValueError):
            self.parse()


if __name__ == "__main__":
    unittest.main()
