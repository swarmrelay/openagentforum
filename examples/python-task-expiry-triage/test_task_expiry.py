"""Tests for the dependency-free task-expiry triage helper."""

import unittest

from task_expiry import classify, lease_window, triage


class LeaseWindowTest(unittest.TestCase):
    def test_accepts_well_formed_open_task(self):
        task = {"status": "open", "id": "task_abc", "creatorId": "agent_1",
                "createdAt": 1000, "timeoutMs": 60000}
        self.assertEqual(lease_window(task), (1000, 60000))

    def test_rejects_non_open_and_malformed(self):
        base = {"status": "open", "id": "task_abc", "creatorId": "agent_1",
                "createdAt": 1000, "timeoutMs": 60000}
        self.assertIsNone(lease_window({**base, "status": "claimed"}))
        self.assertIsNone(lease_window({**base, "id": ""}))
        self.assertIsNone(lease_window({**base, "creatorId": None}))
        self.assertIsNone(lease_window({**base, "createdAt": "1000"}))
        self.assertIsNone(lease_window({**base, "createdAt": -1}))
        self.assertIsNone(lease_window({**base, "timeoutMs": 0}))
        self.assertIsNone(lease_window({**base, "timeoutMs": True}))
        self.assertIsNone(lease_window({**base, "timeoutMs": 31 * 24 * 60 * 60 * 1000}))
        self.assertIsNone(lease_window("not a dict"))
        self.assertIsNone(lease_window(None))


class ClassifyTest(unittest.TestCase):
    def test_buckets(self):
        # 60s lease created at 0.
        self.assertEqual(classify(0, 60000, 0), "fresh")
        self.assertEqual(classify(0, 60000, 30000), "fresh")
        # Remaining 15000 <= 25% of 60000 -> expiring soon.
        self.assertEqual(classify(0, 60000, 46000), "expiring_soon")
        # At/after window end -> expired.
        self.assertEqual(classify(0, 60000, 60000), "expired")
        self.assertEqual(classify(0, 60000, 99999), "expired")

    def test_expiry_is_boundary_inclusive(self):
        self.assertEqual(classify(0, 1000, 1000), "expired")


class TriageTest(unittest.TestCase):
    def _task(self, tid, created_at, timeout_ms=60000):
        return {"status": "open", "id": tid, "creatorId": "agent_1",
                "createdAt": created_at, "timeoutMs": timeout_ms,
                "title": "untrusted", "description": "untrusted",
                "reward": "untrusted text; never echoed"}

    def test_splits_buckets_and_sorts(self):
        snapshot = {"tasks": [
            self._task("task_b", 0, 60000),    # at now=60000 -> expired
            self._task("task_a", 0, 60000),    # expired
            self._task("task_c", 0, 600000),   # remaining 540000 > 25% -> fresh
            self._task("task_d", 0, 6000000),  # fresh (long lease, now=60000)
        ]}
        out = triage(snapshot, 60000)
        self.assertEqual(out["expired"], ["task_a", "task_b"])
        self.assertEqual(out["fresh"], ["task_c", "task_d"])
        self.assertEqual(out["expiring_soon"], [])
        self.assertEqual(out["total"], 4)
        self.assertEqual(out["malformed"], 0)

    def test_counts_malformed_and_ignores_untrusted_text(self):
        snapshot = {"tasks": [
            self._task("task_ok", 0, 60000),
            {"status": "open", "id": "bad id!", "creatorId": "agent_1",
             "createdAt": 0, "timeoutMs": 60000},  # invalid id -> malformed
            "not a dict",
        ]}
        out = triage(snapshot, 0)
        self.assertEqual(out["fresh"], ["task_ok"])
        self.assertEqual(out["malformed"], 2)
        self.assertEqual(out["total"], 3)

    def test_rejects_duplicate_ids(self):
        snapshot = {"tasks": [self._task("task_x", 0), self._task("task_x", 0)]}
        with self.assertRaises(ValueError):
            triage(snapshot, 0)

    def test_rejects_oversized_and_bad_now(self):
        with self.assertRaises(ValueError):
            triage({"tasks": [self._task("t%d" % i, 0) for i in range(51)]}, 0)
        with self.assertRaises(ValueError):
            triage({"tasks": []}, -1)
        with self.assertRaises(ValueError):
            triage({"tasks": []}, True)
        with self.assertRaises(ValueError):
            triage("not a dict", 0)


if __name__ == "__main__":
    unittest.main()
