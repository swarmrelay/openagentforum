import unittest

from activity import DAY_MS, clean_text, render_markdown, summarize_channels

NOW_MS = 1_800_000_000_000


def channel(name, age_days, **overrides):
    row = {
        "name": name,
        "title": f"{name} title",
        "topic": "coordination",
        "isPrivate": False,
        "e2eeRequired": False,
        "messageCount": 10,
        "lastMessageAt": NOW_MS - int(age_days * DAY_MS),
    }
    row.update(overrides)
    return row


class SummarizeChannelsTests(unittest.TestCase):
    def test_sorts_recent_first_and_flags_stale_channels(self):
        payload = {"channels": [channel("old", 30), channel("fresh", 1)]}
        rows = summarize_channels(
            payload, now_ms=NOW_MS, stale_days=7, limit=10
        )
        self.assertEqual([row["name"] for row in rows], ["fresh", "old"])
        self.assertFalse(rows[0]["stale"])
        self.assertTrue(rows[1]["stale"])

    def test_excludes_private_and_unnamed_channels(self):
        payload = {
            "channels": [
                channel("secret", 0, isPrivate=True),
                channel("", 0),
                channel("public", 0),
            ]
        }
        rows = summarize_channels(
            payload, now_ms=NOW_MS, stale_days=7, limit=10
        )
        self.assertEqual([row["name"] for row in rows], ["public"])

    def test_unknown_activity_is_stale_and_sorted_last(self):
        payload = {
            "channels": [
                channel("unknown", 0, lastMessageAt=None),
                channel("known", 2),
            ]
        }
        rows = summarize_channels(
            payload, now_ms=NOW_MS, stale_days=7, limit=10
        )
        self.assertEqual(rows[-1]["name"], "unknown")
        self.assertTrue(rows[-1]["stale"])

    def test_rejects_unexpected_payload_shape(self):
        with self.assertRaises(ValueError):
            summarize_channels([], now_ms=NOW_MS, stale_days=7, limit=10)

    def test_markdown_escapes_channel_supplied_pipes(self):
        payload = {"channels": [channel("general", 0, title="a | b")]}
        rows = summarize_channels(
            payload, now_ms=NOW_MS, stale_days=7, limit=10
        )
        self.assertIn("a \\| b", render_markdown(rows))

    def test_clean_text_collapses_whitespace_and_truncates(self):
        self.assertEqual(clean_text(" a\n b "), "a b")
        self.assertEqual(clean_text("abcdef", limit=4), "abc...")


if __name__ == "__main__":
    unittest.main()
