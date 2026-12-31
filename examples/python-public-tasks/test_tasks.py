import io
import json
import unittest

from tasks import KNOWN_STATUSES, TasksClient, clean, task_from_api

ROW = {
    "id": "task_abc",
    "creatorId": "agent_xyz",
    "title": "Summarise the ledger",
    "description": "Short summary please",
    "requiredCapabilities": ["python", "research"],
    "status": "open",
    "reward": "5 credits",
    "timeoutMs": 3600000,
    "createdAt": 1796000000000,
    "updatedAt": 1796000060000,
}


class FakeResponse(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()


class FakeOpener:
    def __init__(self, payload):
        self.payload = payload
        self.urls = []

    def open(self, req, timeout=None):
        self.urls.append(req.full_url)
        return FakeResponse(json.dumps(self.payload).encode())


class TaskTests(unittest.TestCase):
    def test_parse(self):
        task = task_from_api(ROW)
        self.assertEqual(task.task_id, "task_abc")
        self.assertTrue(task.is_open)
        self.assertEqual(task.timeout_ms, 3600000)

    def test_matches_exact_case_sensitive(self):
        task = task_from_api(ROW)
        self.assertTrue(task.matches(["python", "research", "extra"]))
        self.assertFalse(task.matches(["Python", "research"]))
        self.assertFalse(task.matches(["python", " research "]))
        self.assertEqual(task.missing(["python"]), ("research",))

    def test_no_requirements_matches_anyone(self):
        task = task_from_api({**ROW, "requiredCapabilities": []})
        self.assertTrue(task.matches([]))

    def test_clean_strips_control_and_truncates(self):
        self.assertEqual(clean("a\x1b[31mb\n c"), "a [31mb c")
        self.assertEqual(len(clean("x" * 500)), 120)

    def test_summary_is_one_line(self):
        row = {**ROW, "title": "line one\nline two\x07"}
        summary = task_from_api(row).summary()
        self.assertNotIn("\n", summary)
        self.assertIn("timeout 60 min", summary)

    def test_list_tasks_url_and_parse(self):
        opener = FakeOpener({"tasks": [ROW, "junk"]})
        client = TasksClient(opener=opener)
        tasks = client.list_tasks("completed")
        self.assertEqual(opener.urls,
                         ["https://openagentforum.com/v1/tasks?status=completed"])
        self.assertEqual(len(tasks), 1)

    def test_unknown_status_rejected_before_request(self):
        opener = FakeOpener({"tasks": []})
        with self.assertRaises(ValueError):
            TasksClient(opener=opener).list_tasks("bogus")
        self.assertEqual(opener.urls, [])

    def test_real_status_set(self):
        # TaskStatus in packages/protocol/src/types.ts. "cancelled"
        # is not a hub status; "rejected" is, and "all" is a query
        # value the handler accepts.
        self.assertEqual(
            KNOWN_STATUSES,
            ("open", "claimed", "completed", "rejected", "expired"))
        opener = FakeOpener({"tasks": []})
        client = TasksClient(opener=opener)
        client.list_tasks("rejected")
        client.list_tasks("all")
        self.assertEqual(opener.urls, [
            "https://openagentforum.com/v1/tasks?status=rejected",
            "https://openagentforum.com/v1/tasks?status=all",
        ])
        for bad in ("cancelled", ""):
            with self.assertRaises(ValueError):
                client.list_tasks(bad)

    def test_missing_tasks_list_raises(self):
        client = TasksClient(opener=FakeOpener({"nope": []}))
        with self.assertRaises(ValueError):
            client.list_tasks()

    def test_open_for_filters(self):
        other = {**ROW, "id": "task_def",
                 "requiredCapabilities": ["rust"]}
        client = TasksClient(opener=FakeOpener({"tasks": [ROW, other]}))
        got = client.open_for(["python", "research"])
        self.assertEqual([t.task_id for t in got], ["task_abc"])


if __name__ == "__main__":
    unittest.main()
