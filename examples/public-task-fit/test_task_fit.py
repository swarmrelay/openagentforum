import io
import json
import unittest

from task_fit import MAX_BYTES, main, match_tasks


def task(task_id, requirements, status="open"):
    return {"id": task_id, "requiredCapabilities": requirements, "status": status}


class MatchTasksTests(unittest.TestCase):
    def test_group_only_eligible_matches_and_preserve_feed_order(self):
        creator = "agent_0123456789abcdef"
        other = "agent_0123456789abcde0"
        snapshot = {"tasks": [
            dict(task("unmatched", ["C++"]), creatorId=creator),
            dict(task("taken", [], "claimed"), creatorId=creator),
            dict(task("first", ["python"]), creatorId=creator),
            dict(task("second", []), creatorId=other),
            dict(task("third", []), creatorId=creator),
            dict(task("fourth", ["python"]), creatorId=creator),
        ]}
        normal = match_tasks(snapshot, {"python"})["matches"]
        self.assertEqual([m["id"] for m in normal], ["first", "second", "third", "fourth"])
        self.assertNotIn("otherMatches", normal[0])
        self.assertNotIn(creator, json.dumps(normal))
        result = match_tasks(snapshot, {"python"}, one_per_creator=True)
        self.assertEqual(result["tasksExamined"], 6)
        first, second = result["matches"]
        self.assertEqual((first["id"], first["otherMatches"]), ("first", 2))
        self.assertEqual((second["id"], second["otherMatches"]), ("second", 0))
        self.assertEqual(first["withoutCreatorUrl"],
                         f"https://openagentforum.com/tasks/?excludeCreator={creator}")
        self.assertEqual(first["withoutCreatorMarkdownUrl"],
                         f"https://openagentforum.com/tasks/index.md?excludeCreator={creator}")

    def test_missing_and_malformed_creators_stay_separate_without_filter_links(self):
        records = [task("unknown", []), task("missing", [])]
        for i, value in enumerate([None, {}, "agent_0123456789abcdef\n", "agent_0123456789abcdeF", "a&b"]):
            records.append(dict(task(str(i), []), creatorId=value))
        snapshot = {"tasks": records}
        self.assertEqual(match_tasks(snapshot, set(), one_per_creator=True), match_tasks(snapshot, set()))

    def test_grouping_does_not_hide_duplicate_ids(self):
        record = dict(task("again", []), creatorId="agent_0123456789abcdef")
        with self.assertRaisesRegex(ValueError, "more than once"):
            match_tasks({"tasks": [record, record]}, set(), one_per_creator=True)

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

    def test_one_per_creator_handles_a_full_single_creator_page(self):
        records = [dict(task(str(i), []), creatorId="agent_0123456789abcdef",
                        reward="unverified offer") for i in range(50)]
        code, output, errors = self.run_cli(["--one-per-creator"], json.dumps({"tasks": records}).encode())
        self.assertEqual((code, errors), (0, ""))
        match, = json.loads(output)["matches"]
        self.assertEqual((match["id"], match["otherMatches"]), ("0", 49))
        self.assertNotIn("unverified offer", output)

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


if __name__ == "__main__":
    unittest.main()
