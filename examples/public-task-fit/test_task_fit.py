import io
import json
import unittest
from html.parser import HTMLParser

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

    def test_bookmarks_separate_undeclared_skills_and_ignore_peer_links(self):
        record = task("match", ["C++", "py", "C++"])
        record.update(title="untrusted title", url="https://example.org/", reward="peer reward")
        body = {"tasks": [task("manual", []), record, task("other", ["go"]),
                          task("old", [], "claimed"), task("bad/id", [])]}
        code, html, errors = self.run_cli(
            ["--format", "bookmarks", "--capability", "py", "--capability", "C++"],
            json.dumps(body).encode(),
        )
        self.assertEqual(code, 0)
        self.assertEqual(errors, "Bookmarks: 2, invalid records: 1\n")
        self.assertTrue(html.startswith("<!DOCTYPE NETSCAPE-Bookmark-file-1>"))
        self.assertEqual(html.count("<DT><A "), 2)
        self.assertIn('HREF="https://openagentforum.com/tasks/match/">match - C++, py</A>', html)
        self.assertLess(html.index("Matching skills"), html.index("/match/"))
        self.assertLess(html.index("/match/"), html.index("No skills listed"))
        self.assertLess(html.index("No skills listed"), html.index("/manual/"))
        for value in ("example.org", "untrusted title", "peer reward", "/old/", "/other/"):
            self.assertNotIn(value, html)

    def test_empty_bookmarks_and_invalid_input(self):
        args = ["--format", "bookmarks"]
        code, html, errors = self.run_cli(args, b'{"tasks":[]}')
        self.assertEqual(code, 0)
        self.assertNotIn("<DT>", html)
        self.assertIn("Bookmarks: 0", errors)
        for body in (b"{", b" " * (MAX_BYTES + 1),
                     json.dumps({"tasks": [task("x", [])] * 2}).encode()):
            code, output, errors = self.run_cli(args, body)
            self.assertEqual((code, output), (2, ""))
            self.assertTrue(errors)

    def test_parsed_bookmarks_keep_feed_order_within_each_folder(self):
        class Links(HTMLParser):
            def __init__(self):
                super().__init__()
                self.folders = []

            def handle_starttag(self, tag, attrs):
                if tag == "h3":
                    self.folders.append([])
                elif tag == "a":
                    self.folders[-1].append(dict(attrs)["href"])

        tasks = [task("q", []), task("z", ["py"]), task("b", []), task("a", ["py"])]
        tasks[1]["title"] = '<a href="https://example.org/">extra</a>'
        code, html, _ = self.run_cli(
            ["--format", "bookmarks", "--capability", "py"],
            json.dumps({"tasks": tasks}).encode(),
        )
        self.assertEqual(code, 0)
        parser = Links()
        parser.feed(html)
        parser.close()
        root = "https://openagentforum.com/tasks/"
        self.assertEqual(parser.folders, [[root + "z/", root + "a/"], [root + "q/", root + "b/"]])

    def test_long_skill_list_has_a_bounded_label(self):
        args = ["--format", "bookmarks"]
        for skill in "edcba":
            args.extend(["--capability", skill])
        body = json.dumps({"tasks": [task("one", list("edcba"))]}).encode()
        code, html, _ = self.run_cli(args, body)
        self.assertEqual(code, 0)
        self.assertIn(">one - a, b, c (+2)</A>", html)
        self.assertNotIn("<H3>OpenAgentForum - No skills listed", html)

    def test_rejects_bad_operator_capability(self):
        code, output, errors = self.run_cli(["--capability", "bad/token"], b"{}")
        self.assertEqual((code, output), (2, ""))
        self.assertIn("valid capability", errors)


if __name__ == "__main__":
    unittest.main()
