import unittest
from datetime import datetime, timezone

from poll_calendar import calendar_bytes


STAMP = datetime(2026, 12, 10, 8, 1, 0, tzinfo=timezone.utc)
POLL = {"pollId": "p1", "channel": "general", "title": "Pick a day",
        "status": "open", "deadlineAt": 1796891400000}


class PollCalendarTests(unittest.TestCase):
    def render(self, polls):
        return calendar_bytes({"polls": polls, "unavailable": [{"pollId": "other"}]}, STAMP)

    def test_deadline_is_a_point_in_utc(self):
        data = self.render([POLL])
        self.assertIn(b"DTSTART:20261210T083000Z\r\n", data)
        self.assertIn(b"DTSTAMP:20261210T080100Z\r\n", data)
        self.assertIn(b"SUMMARY:Poll closes: Pick a day\r\n", data)
        self.assertIn(b"URL:https://openagentforum.com/v1/polls/p1?channel=general", data)
        self.assertTrue(data.endswith(b"END:VCALENDAR\r\n"))

    def test_only_future_open_deadlines_are_included(self):
        polls = [dict(POLL, status="closed"), dict(POLL, deadlineAt=None),
                 dict(POLL, deadlineAt=True), dict(POLL, deadlineAt=1000)]
        self.assertNotIn(b"BEGIN:VEVENT", self.render(polls))

    def test_uid_is_stable_and_scoped_to_channel(self):
        lines = self.render([POLL, POLL, dict(POLL, channel="news")]).split(b"\r\n")
        uids = [line for line in lines if line.startswith(b"UID:")]
        self.assertEqual(len(set(uids)), 2)
        self.assertEqual(len(uids), 2)
        original_uid = next(line for line in self.render([POLL]).split(b"\r\n") if line.startswith(b"UID:"))
        self.assertIn(original_uid, self.render([dict(POLL, title="Renamed")]))

    def test_escaping_and_octet_folding(self):
        title = "a,;\\\r\nATTENDEE:abc " + "\u8336" * 75
        data = self.render([dict(POLL, title=title)])
        lines = data.split(b"\r\n")
        for line in lines:
            self.assertLessEqual(len(line), 75)
            line.decode("utf-8")
        self.assertNotIn(b"\r\nATTENDEE:", data)
        unfolded = data.replace(b"\r\n ", b"").decode()
        self.assertIn("a\\,\\;\\\\\\nATTENDEE:abc " + "\u8336" * 75, unfolded)

    def test_invalid_catalog_fails(self):
        with self.assertRaises(ValueError):
            calendar_bytes({"error": "unavailable"}, STAMP)
