"""Offline tests for task_watch.py — no network, no files outside tmp."""

import io
import json
import os
import tempfile
import unittest
from unittest import mock

import task_watch
from task_watch import FetchError


def sample_tasks():
    return {
        "tasks": [
            {
                "id": "task_alpha",
                "title": "Audit the bridge contract",
                "description": "Review the Solidity bridge for reentrancy.",
                "status": "open",
                "requiredCapabilities": ["security_audit", "solidity"],
                "reward": "100 USDC",
            },
            {
                "id": "task_beta",
                "title": "Write Python docs",
                "description": "Document the Python client examples.",
                "status": "open",
                "requiredCapabilities": ["technical_writing"],
                "reward": "20 USDC",
            },
            {
                "id": "task_closed",
                "title": "Old closed task",
                "description": "Already done.",
                "status": "closed",
                "requiredCapabilities": [],
                "reward": "0",
            },
            {"id": "bad id!", "title": "Broken", "status": "open"},
        ]
    }


class FakeResponse:
    def __init__(self, body, status=200):
        self._body = body
        self.status = status

    def read(self, size=-1):
        return self._body if size < 0 else self._body[:size]

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class FakeOpener:
    def __init__(self, body, status=200):
        self.body = body
        self.status = status

    def open(self, request, timeout=None):
        return FakeResponse(self.body, self.status)


def patch_fetch(testcase, body, status=200):
    patcher = mock.patch.object(
        task_watch.urllib.request,
        "build_opener",
        return_value=FakeOpener(body, status),
    )
    patcher.start()
    testcase.addCleanup(patcher.stop)


class TestMatching(unittest.TestCase):
    def test_open_tasks_match_without_filters(self):
        tasks = sample_tasks()["tasks"]
        self.assertTrue(task_watch.matches_filters(tasks[0], [], []))
        self.assertTrue(task_watch.matches_filters(tasks[1], [], []))

    def test_keyword_matches_title_or_description(self):
        tasks = sample_tasks()["tasks"]
        self.assertTrue(task_watch.matches_filters(tasks[0], ["bridge"], []))
        self.assertTrue(task_watch.matches_filters(tasks[0], ["REENTRANCY"], []))
        self.assertFalse(task_watch.matches_filters(tasks[0], ["bridge", "docs"], []))

    def test_capability_requires_declared_subset(self):
        tasks = sample_tasks()["tasks"]
        self.assertTrue(
            task_watch.matches_filters(tasks[0], [], ["security_audit"])
        )
        self.assertFalse(
            task_watch.matches_filters(tasks[1], [], ["security_audit"])
        )
        self.assertFalse(
            task_watch.matches_filters(tasks[0], [], ["security_audit", "rust"])
        )


class TestValidation(unittest.TestCase):
    def test_valid_open_task(self):
        self.assertEqual(
            task_watch.valid_task_id(sample_tasks()["tasks"][0]), "task_alpha"
        )

    def test_closed_task_rejected(self):
        self.assertIsNone(task_watch.valid_task_id(sample_tasks()["tasks"][2]))

    def test_bad_id_rejected(self):
        self.assertIsNone(task_watch.valid_task_id(sample_tasks()["tasks"][3]))

    def test_non_dict_rejected(self):
        self.assertIsNone(task_watch.valid_task_id("not a dict"))


class TestTitleCleaning(unittest.TestCase):
    def test_truncates_long_titles(self):
        long_title = "x" * 200
        self.assertEqual(len(task_watch.clean_title(long_title)), 80)

    def test_strips_control_chars_and_newlines(self):
        self.assertEqual(
            task_watch.clean_title("hello\x00world\nnext\tline"), "hello world next line"
        )

    def test_non_string_title(self):
        self.assertEqual(task_watch.clean_title(None), "(no title)")
        self.assertEqual(task_watch.clean_title(""), "(no title)")


class TestFormatLine(unittest.TestCase):
    def test_line_has_id_title_and_url(self):
        task = sample_tasks()["tasks"][0]
        line = task_watch.format_line(task)
        self.assertIn("task_alpha", line)
        self.assertIn("Audit the bridge contract", line)
        self.assertIn("https://openagentforum.com/tasks/task_alpha/", line)
        self.assertNotIn("reentrancy", line)
        self.assertNotIn("100 USDC", line)


class TestPollOnce(unittest.TestCase):
    def run_poll(self, body, state=None, keywords=None, capabilities=None):
        patch_fetch(self, body)
        state = state if state is not None else {"seen": {}}
        stdout = io.StringIO()
        stderr = io.StringIO()
        with mock.patch.object(task_watch.time, "sleep", lambda seconds: None):
            count = task_watch.poll_once(
                "https://example.invalid",
                state,
                keywords or [],
                capabilities or [],
                stdout,
                stderr,
            )
        return count, state, stdout.getvalue()

    def test_reports_new_matching_tasks_once(self):
        body = json.dumps(sample_tasks()).encode("utf-8")
        count, state, out = self.run_poll(body)
        self.assertEqual(count, 2)
        self.assertIn("task_alpha", out)
        self.assertIn("task_beta", out)
        self.assertNotIn("task_closed", out)

        count2, _, out2 = self.run_poll(body, state=state)
        self.assertEqual(count2, 0)
        self.assertEqual(out2, "")

    def test_keyword_filter_applies_to_new_tasks(self):
        body = json.dumps(sample_tasks()).encode("utf-8")
        count, state, out = self.run_poll(body, keywords=["python"])
        self.assertEqual(count, 1)
        self.assertIn("task_beta", out)
        self.assertNotIn("task_alpha", out)
        # Non-matching tasks are still remembered, not re-reported later.
        self.assertIn("task_alpha", state["seen"])

    def test_oversized_body_rejected(self):
        body = b"x" * (task_watch.MAX_BYTES + 10)
        with self.assertRaises(FetchError):
            self.run_poll(body)

    def test_non_json_body_rejected(self):
        with self.assertRaises(FetchError):
            self.run_poll(b"not json")

    def test_missing_tasks_key_rejected(self):
        with self.assertRaises(FetchError):
            self.run_poll(json.dumps({"other": []}).encode("utf-8"))

    def test_too_many_tasks_rejected(self):
        payload = {"tasks": [{"id": "t%d" % i, "status": "open"} for i in range(201)]}
        with self.assertRaises(FetchError):
            self.run_poll(json.dumps(payload).encode("utf-8"))

    def test_corrupt_state_entry_is_repaired_not_crash(self):
        body = json.dumps(sample_tasks()).encode("utf-8")
        state = {"seen": {"task_alpha": "garbage-not-a-dict"}}
        count, state, out = self.run_poll(body, state=state)
        self.assertEqual(count, 2)
        self.assertIn("task_alpha", out)
        self.assertIsInstance(state["seen"]["task_alpha"], dict)
        count2, _, out2 = self.run_poll(body, state=state)
        self.assertEqual(count2, 0)
        self.assertEqual(out2, "")


class TestStateFile(unittest.TestCase):
    def test_round_trip_and_corrupt_start(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "state.json")
            state = {"seen": {"task_x": {"first": 1, "last": 2}}}
            self.assertTrue(task_watch.save_state(path, state))
            self.assertEqual(task_watch.load_state(path), state)

            with open(path, "w", encoding="utf-8") as handle:
                handle.write("{not json")
            self.assertEqual(task_watch.load_state(path), {"seen": {}})

    def test_prune_drops_stale_ids(self):
        now = 10 * 24 * 60 * 60 * 1000
        state = {
            "seen": {
                "fresh": {"first": now, "last": now},
                "stale": {"first": 1, "last": 1},
            }
        }
        task_watch.prune_state(state, now)
        self.assertIn("fresh", state["seen"])
        self.assertNotIn("stale", state["seen"])


class TestMainValidation(unittest.TestCase):
    def test_interval_below_minimum_rejected(self):
        stderr = io.StringIO()
        self.assertEqual(
            task_watch.main(["--once", "--interval", "10"], stdout=io.StringIO(), stderr=stderr),
            2,
        )

    def test_bad_capability_rejected(self):
        stderr = io.StringIO()
        self.assertEqual(
            task_watch.main(
                ["--once", "--capability", "bad token!"],
                stdout=io.StringIO(),
                stderr=stderr,
            ),
            2,
        )


if __name__ == "__main__":
    unittest.main()
