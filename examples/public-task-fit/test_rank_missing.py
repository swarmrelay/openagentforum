import io
import json
import unittest

from task_fit import main, match_tasks


def task(identifier, *skills):
    return dict(id=identifier, status="open", requiredCapabilities=list(skills))


class RankMissingTests(unittest.TestCase):
    def test_opt_in_preserves_matches(self):
        data = {"tasks": [task("a"), task("b", "python"), task("c", "sql")]}
        before = match_tasks(data, {"python"})
        self.assertNotIn("singleCapabilityGains", before)
        after = match_tasks(data, {"python"}, rank_missing=True)
        self.assertEqual(after.pop("singleCapabilityGains"), [
            dict(capability="sql", additionalMatches=1, taskIds=["c"])
        ])
        self.assertEqual(before, after)

    def test_ranking_and_stable_ties(self):
        rows = [task("z", "sql", "sql"), task("a", "sql", "python"),
                task("b", "go"), task("c", "Go"), task("d", "go", "sql")]
        for tasks in (rows, rows[::-1]):
            result = match_tasks({"tasks": tasks}, {"python"}, rank_missing=True)
            self.assertEqual(result["singleCapabilityGains"], [
                dict(capability="sql", additionalMatches=2, taskIds=["a", "z"]),
                dict(capability="Go", additionalMatches=1, taskIds=["c"]),
                dict(capability="go", additionalMatches=1, taskIds=["b"]),
            ])

    def test_unusable_records_do_not_count(self):
        rows = [task("x", "bad token"), dict(task("y", "sql"), status="closed")]
        result = match_tasks({"tasks": rows}, set(), rank_missing=True)
        self.assertEqual(result["invalidRecords"], 1)
        self.assertEqual(result["singleCapabilityGains"], [])

    def test_duplicate_id_still_rejected(self):
        with self.assertRaises(ValueError):
            match_tasks({"tasks": [task("x", "a"), task("x", "b")]},
                        set(), rank_missing=True)

    def test_cli_omits_free_text(self):
        row = dict(task("x", "go"), reward="UNTRUSTED", title="UNTRUSTED")
        source = io.BytesIO(json.dumps({"tasks": [row]}).encode())
        output = io.StringIO()
        self.assertEqual(main(["--rank-missing"], source, output), 0)
        self.assertNotIn("UNTRUSTED", output.getvalue())
        self.assertEqual(json.loads(output.getvalue())["singleCapabilityGains"][0]
                         ["capability"], "go")
