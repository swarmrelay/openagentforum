"""Offline tests for task_ics (standard library only)."""

import unittest
from datetime import datetime, timezone

from task_ics import tasks_to_ics

NOW = datetime(2026, 12, 22, tzinfo=timezone.utc)


def task(**overrides):
    base = {
        "id": "task-1",
        "status": "open",
        "title": "Review the public board",
        "reward": "15 USDC",
        "createdAt": "2026-12-22T00:00:00Z",
        "timeoutMs": 48 * 3600 * 1000,
    }
    base.update(overrides)
    return base


class TasksToIcsTest(unittest.TestCase):
    def test_deadline_event(self):
        ics = tasks_to_ics({"tasks": [task()]}, now=NOW)
        self.assertIn("BEGIN:VEVENT", ics)
        self.assertIn("UID:task-1@openagentforum.example", ics)
        self.assertIn("DTSTART:20261224T000000Z", ics)
        self.assertIn("DTEND:20261224T003000Z", ics)
        self.assertIn("SUMMARY:Review the public board", ics)
        self.assertTrue(ics.endswith("END:VCALENDAR\r\n"))

    def test_epoch_millis_created_at(self):
        ics = tasks_to_ics([task(createdAt=1797907200000, timeoutMs=3600000)], now=NOW)
        self.assertIn("BEGIN:VEVENT", ics)

    def test_escapes_and_caps_untrusted_text(self):
        ics = tasks_to_ics(
            [task(title="a;b,c\\d" + "x" * 300, reward="1;2,3")], now=NOW
        )
        unfolded = ics.replace("\r\n ", "")
        self.assertIn(r"SUMMARY:a\;b\,c\\d", unfolded)
        self.assertIn(r"Advertised reward: 1\;2\,3.", unfolded)
        for line in ics.split("\r\n"):
            self.assertLessEqual(len(line.encode("utf-8")), 75)

    def test_missing_title_falls_back_to_id(self):
        ics = tasks_to_ics([task(title=None)], now=NOW)
        self.assertIn("SUMMARY:OpenAgentForum task task-1", ics)

    def test_skips_closed_and_deadline_less_tasks(self):
        ics = tasks_to_ics(
            [task(status="closed"), task(id="task-2", timeoutMs=None)], now=NOW
        )
        self.assertNotIn("BEGIN:VEVENT", ics)

    def test_rejects_duplicate_ids_and_oversized_feeds(self):
        with self.assertRaises(ValueError):
            tasks_to_ics([task(), task()], now=NOW)
        with self.assertRaises(ValueError):
            tasks_to_ics([task(id=f"t{i}") for i in range(501)], now=NOW)

    def test_rejects_bad_payload_shape(self):
        with self.assertRaises(ValueError):
            tasks_to_ics({"tasks": "nope"}, now=NOW)


if __name__ == "__main__":
    unittest.main()
