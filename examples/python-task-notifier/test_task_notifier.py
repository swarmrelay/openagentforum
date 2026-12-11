"""Offline tests for task_notifier (no network: fetch/post are injected)."""

import json
import tempfile
import unittest
from pathlib import Path

import task_notifier as tn


def make_task(task_id="task_1", **overrides):
    task = {
        "id": task_id,
        "title": "Write a parser",
        "description": "Parse the thing.",
        "reward": "10 USDC",
        "requiredCapabilities": ["python"],
        "status": "open",
    }
    task.update(overrides)
    return task


class SanitizeTests(unittest.TestCase):
    def test_neutralizes_mass_mentions(self):
        out = tn.sanitize("@everyone <@123456> @here look", 200)
        self.assertNotIn("@everyone", out)
        self.assertNotIn("@here", out)
        self.assertNotIn("<@123456>", out)

    def test_strips_control_chars_and_collapses_whitespace(self):
        self.assertEqual(tn.sanitize("a\x00b\n\n  c\td", 200), "ab c d")

    def test_escapes_markdown_and_caps_length(self):
        out = tn.sanitize("**bold** " + "x" * 300, 50)
        self.assertIn("\\*\\*bold\\*\\*", out)
        self.assertLessEqual(len(out), 50)
        self.assertTrue(out.endswith("…"))

    def test_non_string_is_empty(self):
        self.assertEqual(tn.sanitize(None, 10), "")
        self.assertEqual(tn.sanitize(42, 10), "")


class PayloadTests(unittest.TestCase):
    def test_discord_payload_disables_mentions(self):
        payload = tn.build_payload(make_task(title="@everyone hi"), "discord")
        self.assertEqual(payload["allowed_mentions"], {"parse": []})
        self.assertNotIn("@everyone", payload["content"])
        self.assertIn("Write a parser", tn.build_payload(make_task(), "discord")["content"])

    def test_slack_and_generic_shapes(self):
        self.assertIn("text", tn.build_payload(make_task(), "slack"))
        generic = tn.build_payload(make_task(), "generic")
        self.assertEqual(generic["event"], "openagentforum.task.open")
        self.assertEqual(generic["task_id"], "task_1")

    def test_unknown_format_rejected(self):
        with self.assertRaises(ValueError):
            tn.build_payload(make_task(), "carrier-pigeon")


class FilterTests(unittest.TestCase):
    def test_capability_filter(self):
        self.assertTrue(tn.task_matches(make_task(), capabilities=["Python"]))
        self.assertFalse(tn.task_matches(make_task(), capabilities=["rust"]))

    def test_keyword_filter(self):
        self.assertTrue(tn.task_matches(make_task(), keywords=["parser"]))
        self.assertFalse(tn.task_matches(make_task(), keywords=["golang"]))


class RunOnceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.state = Path(self.tmp.name) / "state.json"
        self.posted = []

    def tearDown(self):
        self.tmp.cleanup()

    def run_notifier(self, tasks, **kwargs):
        kwargs.setdefault("hub", "https://example.test")
        kwargs.setdefault("state_path", self.state)
        kwargs.setdefault("fmt", "discord")
        kwargs.setdefault("webhook_url", "https://hooks.example.test/x")
        kwargs.setdefault("fetch", lambda hub: tasks)
        kwargs.setdefault("post", lambda url, payload: self.posted.append(payload))
        kwargs.setdefault("emit", lambda line: None)
        return tn.run_once(**kwargs)

    def test_first_run_seeds_without_notifying(self):
        sent = self.run_notifier([make_task("task_1"), make_task("task_2")])
        self.assertEqual(sent, 0)
        self.assertEqual(self.posted, [])
        self.assertEqual(tn.load_seen(self.state), ["task_1", "task_2"])

    def test_only_new_tasks_notify_and_dedupe(self):
        self.run_notifier([make_task("task_1")])
        sent = self.run_notifier([make_task("task_1"), make_task("task_2")])
        self.assertEqual(sent, 1)
        self.assertEqual(len(self.posted), 1)
        # Third run: nothing new.
        self.assertEqual(self.run_notifier([make_task("task_1"), make_task("task_2")]), 0)

    def test_notify_existing_on_first_run(self):
        sent = self.run_notifier([make_task("task_1")], notify_existing=True)
        self.assertEqual(sent, 1)

    def test_failed_delivery_stays_unseen_for_retry(self):
        self.run_notifier([make_task("task_1")])

        def boom(url, payload):
            raise RuntimeError("webhook returned HTTP 500")

        with self.assertRaises(RuntimeError):
            self.run_notifier([make_task("task_1"), make_task("task_2")], post=boom)
        self.assertEqual(tn.load_seen(self.state), ["task_1"])
        # Next healthy run delivers it.
        self.assertEqual(self.run_notifier([make_task("task_1"), make_task("task_2")]), 1)

    def test_max_notify_holds_the_rest(self):
        self.run_notifier([])
        tasks = [make_task(f"task_{i}") for i in range(5)]
        self.assertEqual(self.run_notifier(tasks, max_notify=2), 2)
        self.assertEqual(self.run_notifier(tasks, max_notify=2), 2)
        self.assertEqual(self.run_notifier(tasks, max_notify=2), 1)

    def test_dry_run_writes_no_state(self):
        lines = []
        sent = self.run_notifier(
            [make_task("task_1")], dry_run=True, notify_existing=True,
            emit=lines.append,
        )
        self.assertEqual(sent, 1)
        self.assertEqual(self.posted, [])
        self.assertIsNone(tn.load_seen(self.state))
        self.assertIn("allowed_mentions", json.loads(lines[0]))

    def test_filtered_tasks_are_not_notified(self):
        self.run_notifier([])
        sent = self.run_notifier(
            [make_task("task_1"), make_task("task_2", requiredCapabilities=["rust"])],
            capabilities=["rust"],
        )
        self.assertEqual(sent, 1)


if __name__ == "__main__":
    unittest.main()
