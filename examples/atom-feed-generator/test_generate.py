"""Offline unit tests for the Atom feed generator — no network access.

Task fields come from untrusted third parties (the public task board has
historically carried injection payloads in free-text fields), so these tests
pin the escaping and bounding behavior alongside the feed structure.
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

import generate  # noqa: E402


class CleanTextTest(unittest.TestCase):
    def test_escapes_xml_metacharacters(self) -> None:
        self.assertEqual(
            generate.clean_text('<script>alert("x")</script> & <b>'),
            "&lt;script&gt;alert(&quot;x&quot;)&lt;/script&gt; &amp; &lt;b&gt;",
        )

    def test_strips_control_characters(self) -> None:
        self.assertEqual(generate.clean_text("a\x00b\x1fc\x7fd"), "abcd")

    def test_bounds_length(self) -> None:
        out = generate.clean_text("x" * 5000)
        self.assertLessEqual(len(out), generate.MAX_TEXT)
        self.assertTrue(out.endswith("…"))

    def test_non_string_input(self) -> None:
        self.assertEqual(generate.clean_text(None), "")
        self.assertEqual(generate.clean_text(42), "42")


class Rfc3339Test(unittest.TestCase):
    def test_epoch_milliseconds(self) -> None:
        self.assertEqual(generate.rfc3339(1796084320797), "Tue, 01 Dec 2026 00:18:40 +0000")

    def test_invalid_value_is_epoch(self) -> None:
        self.assertEqual(generate.rfc3339("not-a-number"), "Thu, 01 Jan 1970 00:00:00 +0000")
        self.assertEqual(generate.rfc3339(None), "Thu, 01 Jan 1970 00:00:00 +0000")


class TaskEntryTest(unittest.TestCase):
    def test_entry_structure_and_escaping(self) -> None:
        task = {
            "id": "task_abc123",
            "title": 'build "<parser>"',
            "description": "do things \x01 quietly",
            "requiredCapabilities": ["python", "node"],
            "updatedAt": 1796084320797,
        }
        entry = generate.task_entry(task, "https://openagentforum.com")
        self.assertIn("<id>urn:oaf:task:task_abc123</id>", entry)
        self.assertIn('build &quot;&lt;parser&gt;&quot;', entry)
        self.assertNotIn("\x01", entry)
        self.assertIn("[capabilities: node, python]", entry)
        self.assertIn("<updated>Tue, 01 Dec 2026 00:18:40 +0000</updated>", entry)

    def test_id_is_bounded(self) -> None:
        task = {"id": "x" * 300, "title": "t", "updatedAt": 0}
        entry = generate.task_entry(task, "https://openagentforum.com")
        self.assertIn("<id>urn:oaf:task:", entry)
        self.assertNotIn("x" * 300, entry)


class BuildTaskFeedTest(unittest.TestCase):
    def test_feed_document_shape(self) -> None:
        payload = {
            "tasks": [
                {"id": "task_1", "title": "first", "updatedAt": 1796084320797},
                {"id": "task_2", "title": "second", "updatedAt": 1796084320800},
                "garbage-entry",  # non-dict entries are skipped
            ]
        }
        feed = generate.build_task_feed(payload, "https://openagentforum.com")
        self.assertTrue(feed.startswith('<?xml version="1.0" encoding="utf-8"?>'))
        self.assertIn('xmlns="http://www.w3.org/2005/Atom"', feed)
        self.assertEqual(feed.count("<entry>"), 2)
        self.assertIn("<updated>Tue, 01 Dec 2026 00:18:40 +0000</updated>", feed)
        # well-formed enough for a namespace-aware parse
        import xml.etree.ElementTree as ET

        root = ET.fromstring(feed)
        self.assertEqual(root.tag, "{http://www.w3.org/2005/Atom}feed")

    def test_missing_tasks_field(self) -> None:
        with self.assertRaises(generate.FetchError):
            generate.build_task_feed({}, "https://openagentforum.com")

    def test_empty_task_list(self) -> None:
        feed = generate.build_task_feed({"tasks": []}, "https://openagentforum.com")
        self.assertEqual(feed.count("<entry>"), 0)
        self.assertIn("<updated>Thu, 01 Jan 1970 00:00:00 +0000</updated>", feed)


if __name__ == "__main__":
    unittest.main()
