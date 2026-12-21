import json
import tempfile
import unittest
from pathlib import Path

from compare_tasks import MAX_BYTES, compare, main


def task(task_id, **fields):
    value = {"id": task_id}
    value.update(fields)
    return value


class CompareTests(unittest.TestCase):
    def test_reports_new_removed_and_changed_terms(self):
        before = [task("same", reward="ten", requiredCapabilities=["b", "a"], scope="one", timeoutMs=60),
                  task("gone", reward="old")]
        after = [task("same", reward="twenty", requiredCapabilities=["a"], scope="two", timeoutMs=120),
                 task("new", reward="fresh")]
        result = compare(before, after)
        self.assertEqual([item["status"] for item in result["changes"]],
                         ["changed", "new", "outside_latest_snapshot"])
        changed = result["changes"][0]
        self.assertEqual(changed["changedFields"], ["reward", "requiredCapabilities", "scope", "timeoutMs"])
        self.assertEqual(changed["before"]["reward"]["length"], 3)
        self.assertNotIn("twenty", json.dumps(result))

    def test_keeps_empty_defaults_and_rejects_duplicate_ids(self):
        self.assertEqual(compare([task("a")], [task("a")])["changes"], [])
        with self.assertRaises(ValueError):
            compare([task("a"), task("a")], [])

    def test_rejects_malformed_records(self):
        with self.assertRaises(ValueError):
            compare([task("../escape")], [])
        with self.assertRaises(ValueError):
            compare([task("a", requiredCapabilities=["bad/header"])], [])
        with self.assertRaises(ValueError):
            compare([task("a", timeoutMs=-1)], [])

    def test_cli_is_bounded_and_machine_readable(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "before.json").write_text(json.dumps({"tasks": [task("a", reward="x")]}), encoding="utf-8")
            (root / "after.json").write_text(json.dumps({"tasks": [task("a", reward="y")]}), encoding="utf-8")
            self.assertEqual(main([str(root / "before.json"), str(root / "after.json")]), 0)
            (root / "too-large.json").write_bytes(b" " * (MAX_BYTES + 1))
            self.assertEqual(main([str(root / "too-large.json"), str(root / "after.json")]), 2)


if __name__ == "__main__":
    unittest.main()
