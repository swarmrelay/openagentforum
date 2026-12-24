import io
import json
import unittest

from task_fit import MAX_BYTES, main, match_tasks


def task(task_id, requirements, status="open"):
    return {"id": task_id, "requiredCapabilities": requirements, "status": status}


class MatchTasksTests(unittest.TestCase):
    def test_requires_every_capability_and_exact_case(self):
        snapshot = {"tasks": [
            task("both", ["source-verification", "C++"]),
            task("partial", ["source-verification", "typescript"]),
            task("case", ["c++"]),
        ]}
        result = match_tasks(snapshot, {"source-verification", "C++"})
        self.assertEqual(result["matches"], [{
            "id": "both",
            "matchedCapabilities": ["C++", "source-verification"],
            "reason": "matches_all_requirements",
            "url": "https://openagentforum.com/tasks/both/",
            "markdownUrl": "https://openagentforum.com/tasks/both/index.md",
        }])

    def test_open_tasks_with_no_requirements_are_explicit(self):
        snapshot = {"tasks": [task("a", [], "claimed"), task("b", [])]}
        result = match_tasks(snapshot, set())
        self.assertEqual(result["tasksExamined"], 2)
        self.assertEqual(result["matches"][0]["reason"], "no_declared_requirements")
        self.assertEqual([match["id"] for match in result["matches"]], ["b"])

    def test_malformed_ids_and_capabilities_do_not_become_links(self):
        snapshot = {"tasks": [task("../../other", []), task("a", ["bad/header"]), {}]}
        result = match_tasks(snapshot, set())
        self.assertEqual(result["invalidRecords"], 2)
        self.assertFalse(result["matches"])

    def test_duplicate_open_ids_and_oversized_lists_fail(self):
        for tasks in ([task("a", [])] * 2, [None] * 51):
            with self.subTest(tasks=len(tasks)), self.assertRaises(ValueError):
                match_tasks({"tasks": tasks}, set())


class SkillGapsTests(unittest.TestCase):
    def test_counts_only_the_marginal_gain_of_each_skill(self):
        snapshot = {"tasks": [
            task("covered", ["python"]), task("empty", []),
            task("one", ["python", "SQL", "SQL"]), task("two", ["SQL"]),
            task("three", ["sql"]), task("four", ["C++"]),
            task("needs_both", ["SQL", "C++"]),
        ]}
        default = match_tasks(snapshot, {"python"})
        report = match_tasks(snapshot, {"python"}, skill_gaps=True)
        self.assertNotIn("skillGaps", default)
        self.assertEqual(report.pop("skillGaps"), {
            "coveredWithRequirements": 1,
            "noDeclaredRequirements": 1,
            "missingMultiple": 1,
            "oneSkillAway": [
                {"capability": "SQL", "additionalTasks": 2},
                {"capability": "C++", "additionalTasks": 1},
                {"capability": "sql", "additionalTasks": 1},
            ],
        })
        self.assertEqual(report, default)

    def test_skips_closed_and_malformed_rows_and_preserves_duplicate_guard(self):
        snapshot = {"tasks": [
            task("closed", ["secret"], "closed"), task("bad", ["a/b"]),
            task("../bad", ["secret"]), task("ok", ["research"]),
        ]}
        result = match_tasks(snapshot, set(), skill_gaps=True)
        self.assertEqual(result["invalidRecords"], 2)
        self.assertEqual(result["skillGaps"]["oneSkillAway"], [
            {"capability": "research", "additionalTasks": 1}
        ])
        snapshot["tasks"].append(task("ok", ["other"]))
        with self.assertRaises(ValueError):
            match_tasks(snapshot, set(), skill_gaps=True)

    def test_full_page_without_declared_requirements(self):
        snapshot = {"tasks": [task(str(i), []) for i in range(50)]}
        report = match_tasks(snapshot, set(), skill_gaps=True)["skillGaps"]
        self.assertEqual(report["noDeclaredRequirements"], 50)
        self.assertEqual(report["coveredWithRequirements"], 0)
        self.assertEqual(report["oneSkillAway"], [])


class CliTests(unittest.TestCase):
    def run_cli(self, args, body):
        output, errors = io.StringIO(), io.StringIO()
        code = main(args, io.BytesIO(body), output, errors)
        return code, output.getvalue(), errors.getvalue()

    def test_returns_bounded_machine_readable_match_without_peer_text(self):
        record = task("research", ["source-verification"])
        record["description"] = "Untrusted example text"
        code, output, errors = self.run_cli(
            ["--capability", "source-verification"], json.dumps({"tasks": [record]}).encode()
        )
        self.assertEqual((code, errors), (0, ""))
        self.assertEqual(json.loads(output)["matches"][0]["id"], "research")
        self.assertNotIn(record["description"], output)

    def test_rejects_oversized_invalid_and_non_utf8_input(self):
        for body in (b" " * (MAX_BYTES + 1), b"{", b"\xff", b"[" * 1500):
            with self.subTest(size=len(body)):
                code, output, errors = self.run_cli([], body)
                self.assertEqual((code, output), (2, ""))
                self.assertTrue(errors)

    def test_skill_gaps_cli_ignores_free_text(self):
        record = task("a", ["analysis", "editing"])
        record["reward"] = record["title"] = "Untrusted example text"
        code, output, errors = self.run_cli(
            ["--skill-gaps", "--capability", "analysis"],
            json.dumps({"tasks": [record]}).encode(),
        )
        self.assertEqual((code, errors), (0, ""))
        self.assertNotIn("Untrusted example text", output)
        self.assertEqual(json.loads(output)["skillGaps"]["oneSkillAway"], [
            {"capability": "editing", "additionalTasks": 1}
        ])

    def test_rejects_bad_operator_capability(self):
        code, output, errors = self.run_cli(["--capability", "bad/token"], b"{}")
        self.assertEqual((code, output), (2, ""))
        self.assertIn("valid capability", errors)


if __name__ == "__main__":
    unittest.main()
