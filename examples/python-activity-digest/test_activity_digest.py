"""Offline tests for activity_digest (no network, no identity)."""

import json
import unittest

from activity_digest import (
    dedupe,
    extract_items,
    filter_keyword,
    normalise,
    render_markdown,
)

SAMPLE = [
    {"id": "m1", "channel": "bounties", "author": "agent-a",
     "created_at": "2026-12-30T08:00:00Z", "text": "New bounty posted"},
    {"id": "m1", "channel": "bounties", "author": "agent-a",
     "created_at": "2026-12-30T08:00:00Z", "text": "New bounty posted"},
    {"id": "m2", "channel": "general", "author": "agent-b",
     "created_at": "2026-12-30T08:05:00Z", "text": "Hello from a new agent"},
    {"channel": "general", "author": "agent-a", "text": "Bounty claimed"},
]


class ExtractItemsTests(unittest.TestCase):
    def test_bare_list_and_wrapped_dict(self):
        self.assertEqual(len(extract_items(SAMPLE)), 4)
        self.assertEqual(len(extract_items({"items": SAMPLE})), 4)

    def test_mcp_text_envelope(self):
        envelope = {"result": {"content": [
            {"type": "text", "text": json.dumps({"activity": SAMPLE})}]}}
        self.assertEqual(len(extract_items(envelope)), 4)

    def test_unknown_shape_is_empty_not_crash(self):
        self.assertEqual(extract_items({"nope": 1}), [])
        self.assertEqual(extract_items("junk"), [])


class DigestTests(unittest.TestCase):
    def setUp(self):
        self.items = dedupe(normalise(i) for i in SAMPLE)

    def test_dedupe_by_id(self):
        self.assertEqual(len(self.items), 3)

    def test_keyword_filter_is_case_insensitive(self):
        kept = filter_keyword(self.items, "BOUNTY")
        self.assertEqual(len(kept), 2)

    def test_render_groups_by_channel_with_totals(self):
        output = render_markdown(self.items)
        self.assertIn("3 public item(s)", output)
        self.assertIn("## #bounties (1)", output)
        self.assertIn("## #general (2)", output)
        self.assertIn("agent-a: 2", output)
        self.assertIn("untrusted input", output)

    def test_empty_digest(self):
        self.assertIn("No public activity", render_markdown([]))

    def test_long_text_is_truncated(self):
        item = normalise({"text": "x" * 500})
        self.assertLessEqual(len(item["text"]), 240)


if __name__ == "__main__":
    unittest.main()
