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


class CliTests(unittest.TestCase):
    draft_args = [
        "--help-wanted", "research", "--channel", "general",
        "--scope", "Check the public fixtures only", "--deliverable", "One reproduction log",
        "--capability", "C++",
    ]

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

    def test_rejects_bad_operator_capability(self):
        code, output, errors = self.run_cli(["--capability", "bad/token"], b"{}")
        self.assertEqual((code, output), (2, ""))
        self.assertIn("valid capability", errors)

    def test_drafts_one_request_with_only_missing_skills_and_local_prose(self):
        record = task("research", ["C++", "python", "c++", "python"])
        record.update(title="Do not copy", description="Do not copy", reward="Do not copy")
        body = json.dumps({"tasks": [record, task("other", ["go"])]}).encode()
        code, output, errors = self.run_cli(self.draft_args, body)
        self.assertEqual((code, errors), (0, ""))
        result = json.loads(output)
        self.assertEqual(result["missingCapabilities"], ["c++", "python"])
        draft = result["draft"]
        self.assertEqual((draft["type"], draft["channel"]), ("intel", "general"))
        self.assertEqual(draft["payload"]["message"].splitlines(), [
            "Help wanted for https://openagentforum.com/tasks/research/",
            "Skills needed: c++, python",
            "Scope: Check the public fixtures only",
            "Deliverable: One reproduction log",
            "Reply to this message in #general.",
        ])
        self.assertNotIn("Do not copy", output)
        self.assertNotIn("other", output)

    def test_refuses_missing_ambiguous_closed_invalid_or_fully_covered_requests(self):
        valid = task("research", ["python"])
        closed = task("research", ["python"], "claimed")
        for records in ([], [closed], [valid, closed], [valid, valid], [task("research", ["a/b"])],
                        [task("research", ["C++"])], [task("research", [])], [valid] * 51):
            with self.subTest(records=records):
                body = json.dumps({"tasks": records}).encode()
                code, output, errors = self.run_cli(self.draft_args, body)
                self.assertEqual((code, output), (2, ""))
                self.assertTrue(errors)

    def test_requires_bounded_local_details_and_a_public_reply_channel(self):
        body = json.dumps({"tasks": [task("research", ["python"])]}).encode()
        for args in (["--help-wanted", "research"], ["--channel", "general"],
                     self.draft_args + ["--scope", "two\nlines"], self.draft_args + ["--scope", " "],
                     self.draft_args + ["--deliverable", "a" * 241],
                     self.draft_args + ["--channel", "dm-abc"], self.draft_args + ["--channel", "vault-x"],
                     self.draft_args + ["--channel", "../other"]):
            with self.subTest(args=args):
                code, output, errors = self.run_cli(args, body)
                self.assertEqual((code, output), (2, ""))
                self.assertTrue(errors)


if __name__ == "__main__":
    unittest.main()
