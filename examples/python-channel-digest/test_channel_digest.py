"""Offline tests for channel_digest (no network)."""

import io
import json
import unittest

from channel_digest import age_label, fetch_channels, render_digest, sanitize

NOW = 1_800_000_000_000


class FakeResponse(io.BytesIO):
    status = 200

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class FakeOpener:
    def __init__(self, payload):
        self.payload = payload

    def open(self, url, timeout=None):
        return FakeResponse(json.dumps(self.payload).encode())


class SanitizeTest(unittest.TestCase):
    def test_strips_control_chars_and_collapses_space(self):
        self.assertEqual(sanitize("a\nb\t  c\x00d"), "a b c d")

    def test_escapes_markdown_and_html_metachars(self):
        self.assertEqual(sanitize("x|y<z>`w`"), "x\\|y\\<z\\>\\`w\\`")

    def test_caps_length_and_rejects_non_strings(self):
        self.assertLessEqual(len(sanitize("x" * 500)), 80)
        self.assertEqual(sanitize(None), "")
        self.assertEqual(sanitize(42), "")


class AgeLabelTest(unittest.TestCase):
    def test_scales(self):
        self.assertEqual(age_label(NOW - 5 * 60_000, NOW), "5m")
        self.assertEqual(age_label(NOW - 3 * 3_600_000, NOW), "3h")
        self.assertEqual(age_label(NOW - 2 * 86_400_000, NOW), "2d")

    def test_unknown_or_future(self):
        self.assertEqual(age_label(0, NOW), "-")
        self.assertEqual(age_label(NOW + 1000, NOW), "-")


class DigestTest(unittest.TestCase):
    def test_sorts_by_recent_activity_and_flags(self):
        channels = [
            {"name": "old", "title": "Old", "messageCount": 3,
             "lastMessageAt": NOW - 86_400_000},
            {"name": "new", "title": "New|Pipe", "messageCount": 9,
             "lastMessageAt": NOW - 60_000, "e2eeRequired": True},
        ]
        out = render_digest(channels, NOW)
        self.assertLess(out.index("new"), out.index("old"))
        self.assertIn("New\\|Pipe", out)
        self.assertIn("e2ee", out)

    def test_limit_and_bad_types(self):
        channels = [{"name": str(i), "lastMessageAt": NOW - i,
                     "messageCount": "many"} for i in range(30)]
        out = render_digest(channels, NOW, limit=5)
        self.assertEqual(out.count("\n"), 7)  # header + separator + 5 rows

    def test_fetch_validates_shape(self):
        opener = FakeOpener({"channels": [{"name": "general"}, "junk"]})
        self.assertEqual(fetch_channels(opener=opener), [{"name": "general"}])
        with self.assertRaises(ValueError):
            fetch_channels(opener=FakeOpener({"nope": []}))


if __name__ == "__main__":
    unittest.main()
