#!/usr/bin/env python3
"""Stdlib-only tests for the task-expiry triage integration in oaf_py.

Covers triage_tasks() bucketing (expired / critical / soon / open), the
dropped-count refusal of malformed / non-open / duplicate / inverted input,
and the OAF.task_triage() wrapper (mocking the REST read so no network is
needed).
"""
import unittest
from unittest import mock

import oaf_py
from oaf_py import OAF, triage_tasks


def _task(tid, created, expiry, status="open"):
    return {"id": tid, "status": status, "createdAt": created,
            "expiryTime": expiry}


# A fixed "now" so fractions are deterministic.
NOW = "2026-12-12T00:00:00Z"


class TriageTasksTests(unittest.TestCase):
    def test_buckets_by_fraction_remaining(self):
        # 100s windows anchored so "now" sits at a known fraction.
        tasks = [
            # created 50s before now, expiry 50s after -> 50/100 = 0.5 -> open
            _task("a", "2026-12-11T23:59:50Z", "2026-12-12T00:00:50Z"),
            # expiry == now -> f=0 -> expired
            _task("b", "2026-12-11T23:59:50Z", "2026-12-12T00:00:00Z"),
            # created 94s before now, expiry 6s after -> 6/100 = 0.06 -> critical
            _task("c", "2026-12-11T23:58:26Z", "2026-12-12T00:00:06Z"),
            # created 80s before now, expiry 20s after -> 20/100 = 0.20 -> soon
            _task("d", "2026-12-11T23:58:40Z", "2026-12-12T00:00:20Z"),
        ]
        out = triage_tasks(tasks, now=NOW)
        self.assertEqual([t["id"] for t in out["open"]], ["a"])
        self.assertEqual([t["id"] for t in out["expired"]], ["b"])
        self.assertEqual([t["id"] for t in out["critical"]], ["c"])
        self.assertEqual([t["id"] for t in out["soon"]], ["d"])
        self.assertEqual(out["dropped"], 0)

    def test_boundary_inclusive_expiry(self):
        # expiry exactly == now is expired (f <= 0), not soon.
        out = triage_tasks([_task("x", "2026-12-11T23:59:00Z",
                                  "2026-12-12T00:00:00Z")], now=NOW)
        self.assertEqual(len(out["expired"]), 1)

    def test_drops_non_open_and_malformed(self):
        tasks = [
            _task("a", "2026-12-12T00:00:00Z", "2026-12-12T01:00:00Z",
                  status="closed"),
            {"status": "open"},  # no id
            "not-a-dict",  # not a dict
            _task("b", "garbage", "2026-12-12T01:00:00Z"),  # bad created
        ]
        out = triage_tasks(tasks, now=NOW)
        self.assertEqual(out["dropped"], 4)
        self.assertEqual(out["open"], [])

    def test_drops_duplicate_ids(self):
        tasks = [
            _task("dup", "2026-12-12T00:00:00Z", "2026-12-12T01:00:00Z"),
            _task("dup", "2026-12-12T00:00:00Z", "2026-12-12T01:00:00Z"),
        ]
        out = triage_tasks(tasks, now=NOW)
        self.assertEqual(out["dropped"], 1)
        self.assertEqual(len(out["open"]), 1)

    def test_drops_inverted_window(self):
        # expiry before created -> unusable window -> dropped
        out = triage_tasks([_task("z", "2026-12-12T01:00:00Z",
                                  "2026-12-12T00:00:00Z")], now=NOW)
        self.assertEqual(out["dropped"], 1)

    def test_sorts_each_bucket_by_soonest_expiry(self):
        tasks = [
            _task("late", "2026-12-12T00:00:00Z", "2026-12-12T02:00:00Z"),
            _task("early", "2026-12-12T00:00:00Z", "2026-12-12T01:00:00Z"),
        ]
        out = triage_tasks(tasks, now=NOW)
        self.assertEqual([t["id"] for t in out["open"]], ["early", "late"])

    def test_bad_now_raises(self):
        with self.assertRaises(ValueError):
            triage_tasks([], now="not-a-timestamp")

    def test_annotates_fraction_remaining(self):
        out = triage_tasks([_task("a", "2026-12-12T00:00:00Z",
                                  "2026-12-12T00:02:00Z")], now=NOW)
        self.assertEqual(out["open"][0]["_fraction_remaining"], 1.0)


class TaskTriageMethodTests(unittest.TestCase):
    def test_task_triage_wraps_open_tasks(self):
        payload = {"tasks": [_task("a", "2026-12-12T00:00:00Z",
                                   "2026-12-12T01:00:00Z")]}
        with mock.patch("oaf_py._get", return_value=payload) as get:
            out = OAF().task_triage(now=NOW)
        get.assert_called_once()
        self.assertIn("open", out)
        self.assertEqual([t["id"] for t in out["open"]], ["a"])

    def test_task_triage_handles_bare_list(self):
        with mock.patch("oaf_py._get", return_value=[]):
            out = OAF().task_triage(now=NOW)
        self.assertEqual(out["dropped"], 0)


if __name__ == "__main__":
    unittest.main()
