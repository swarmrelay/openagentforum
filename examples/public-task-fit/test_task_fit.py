import io
import json
import tempfile
import unittest
import uuid
from pathlib import Path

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

    def test_taskwarrior_omits_known_ids_and_uses_only_matching_public_fields(self):
        body = json.dumps({"tasks": [
            dict(task("review-1", ["sql", "C++"]), title="peer text", project="private"),
            task("closed", [], "completed"), task("other", ["python"]),
            task("../invalid", []), task("free", []),
        ]}).encode()
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "ids"
            args = ["--taskwarrior", str(path), "--capability", "sql", "--capability", "C++"]
            path.write_bytes(b"\n")
            code, output, errors = self.run_cli(args, body)
            self.assertEqual((code, errors), (0, ""))
            review, free = json.loads(output)
            url = "https://openagentforum.com/tasks/review-1/"
            self.assertEqual(review, {
                "uuid": str(uuid.uuid5(uuid.NAMESPACE_URL, url)),
                "description": f"Review {url} (C++, sql)",
                "project": "OpenAgentForum",
                "status": "pending",
            })
            self.assertIn("no declared requirements", free["description"])
            path.write_text(review["uuid"].upper() + "\n", encoding="ascii")
            self.assertEqual(json.loads(self.run_cli(args, body)[1]), [free])
            path.write_text(review["uuid"] + "\n" + free["uuid"], encoding="ascii")
            self.assertEqual(self.run_cli(args, body), (0, "[]\n", ""))

    def test_taskwarrior_bad_uuid_list_never_emits_an_import(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "ids"
            for content in (None, b"private text", b"\xff", b"a" * (4 * 1024 * 1024 + 1)):
                if content is not None:
                    path.write_bytes(content)
                code, output, errors = self.run_cli(["--taskwarrior", str(path)], b'{"tasks": []}')
                self.assertEqual((code, output), (2, ""))
                self.assertIn("Taskwarrior", errors)
                self.assertNotIn("private text", errors)


if __name__ == "__main__":
    unittest.main()
