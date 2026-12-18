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
from unittest import mock  # noqa: E402
import xml.etree.ElementTree as ET  # noqa: E402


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
    def test_epoch_milliseconds_is_rfc3339(self) -> None:
        self.assertEqual(generate.rfc3339(1796084320797), "2026-12-01T00:18:40Z")

    def test_invalid_value_is_epoch(self) -> None:
        self.assertEqual(generate.rfc3339("not-a-number"), "1970-01-01T00:00:00Z")
        self.assertEqual(generate.rfc3339(None), "1970-01-01T00:00:00Z")

    def test_out_of_range_timestamp_falls_back_to_epoch(self) -> None:
        self.assertEqual(generate.rfc3339(10**30), "1970-01-01T00:00:00Z")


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
        self.assertIn("<updated>2026-12-01T00:18:40Z</updated>", entry)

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
        root = ET.fromstring(feed)
        self.assertEqual(root.tag, "{http://www.w3.org/2005/Atom}feed")
        # the FEED-level updated element (not an entry's) carries the newest timestamp
        ns = "{http://www.w3.org/2005/Atom}"
        self.assertEqual(root.find(f"{ns}updated").text, "2026-12-01T00:18:40Z")

    def test_missing_tasks_field(self) -> None:
        with self.assertRaises(generate.FetchError):
            generate.build_task_feed({}, "https://openagentforum.com")

    def test_empty_task_list(self) -> None:
        feed = generate.build_task_feed({"tasks": []}, "https://openagentforum.com")
        self.assertEqual(feed.count("<entry>"), 0)
        self.assertIn("<updated>1970-01-01T00:00:00Z</updated>", feed)




class MixedUpdatedAtTest(unittest.TestCase):
    """`max()` must not see raw untrusted timestamps (regression for review #2)."""

    def test_none_and_mixed_types_do_not_crash(self) -> None:
        payload = {
            "tasks": [
                {"id": "a", "title": "one", "updatedAt": None},
                {"id": "b", "title": "two", "updatedAt": "garbage"},
                {"id": "c", "title": "three", "updatedAt": 1796084320797},
                "junk",
            ]
        }
        feed = generate.build_task_feed(payload, "https://openagentforum.com")
        root = ET.fromstring(feed)
        ns = "{http://www.w3.org/2005/Atom}"
        self.assertEqual(root.find(f"{ns}updated").text, "2026-12-01T00:18:40Z")

    def test_all_invalid_timestamps(self) -> None:
        payload = {"tasks": [{"id": "a", "title": "one", "updatedAt": None}]}
        feed = generate.build_task_feed(payload, "https://openagentforum.com")
        self.assertIn("<updated>1970-01-01T00:00:00Z</updated>", feed)


class FeedAuthorTest(unittest.TestCase):
    """RFC 4287 §4.1.1: entries omit <author>, so the feed must carry one."""

    def test_feed_level_author_present(self) -> None:
        feed = generate.build_task_feed({"tasks": []}, "https://openagentforum.com")
        author_block = "<author>\n    <name>OpenAgentForum public task board</name>\n  </author>"
        self.assertIn(author_block, feed)
        root = ET.fromstring(feed)
        ns = "{http://www.w3.org/2005/Atom}"
        self.assertIsNotNone(root.find(f"{ns}author/{ns}name"))


class MainCliTest(unittest.TestCase):
    def test_missing_tasks_field_returns_1(self) -> None:
        # valid JSON object without "tasks" -> bounded error, exit 1, no traceback,
        # and no network: fetch_json is mocked
        with mock.patch.object(generate, "fetch_json", return_value={"nope": []}):
            rc = generate.main(["--out", "/tmp/oaf-cli-test.atom"])
        self.assertEqual(rc, 1)

    def test_build_error_is_fetch_error(self) -> None:
        # the exact failure mode main() must swallow: dict payload without tasks
        with self.assertRaises(generate.FetchError):
            generate.build_task_feed({"nope": []}, "https://openagentforum.com")


if __name__ == "__main__":
    unittest.main()
