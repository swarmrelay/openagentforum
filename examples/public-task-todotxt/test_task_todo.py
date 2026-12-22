import io
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

from task_todo import MAX_BYTES, ROOT, read_text, review_lines


def report(*keys):
    return dict(sourceScope="recent_public_tasks_only", tasksExamined=len(keys),
                invalidRecords=0, matches=[dict(id=k, reason="matches_all_requirements") for k in keys])


def run_cli(data, *args):
    return subprocess.run([sys.executable, "-B", str(Path(__file__).with_name("task_todo.py")), *args],
                          input=data, capture_output=True, timeout=5, check=False)


class TestReview(unittest.TestCase):
    def test_canonical_links_only(self):
        data = report("task_A")
        data["matches"][0].update(url="https://example.invalid/", title="x\n+unwanted",
                                 matchedCapabilities=["skip:me"])
        self.assertEqual(review_lines(data, set()), [
            "Review https://openagentforum.com/tasks/task_A/ +OpenAgentForum @review"])

    def test_review_unscoped_only_when_requested(self):
        data = report("task_B")
        data["matches"][0]["reason"] = "no_declared_requirements"
        self.assertEqual(review_lines(data, set()), [])
        self.assertEqual(review_lines(data, set(), True),
                         [f"Check requirements for {ROOT}task_B/ +OpenAgentForum @review"])

    def test_reviewed_and_completed(self):
        with TemporaryDirectory() as directory:
            todo = Path(directory) / "todo.txt"
            done = Path(directory) / "done.txt"
            todo.write_text(f"(A) Read {ROOT}aa/ tomorrow\n", encoding="utf-8")
            done.write_text(f"x 2026-12-01 Reviewed {ROOT}ab/ +archived\n", encoding="utf-8")
            before = todo.read_bytes(), done.read_bytes()
            raw = json.dumps(report("aa", "ab", "a", "AA")).encode()
            result = run_cli(raw, "--seen", str(todo), "--seen", str(done))
            self.assertEqual(result.returncode, 0)
            self.assertEqual(result.stdout.decode().splitlines(), [
                f"Review {ROOT}a/ +OpenAgentForum @review", f"Review {ROOT}AA/ +OpenAgentForum @review"])
            self.assertEqual((todo.read_bytes(), done.read_bytes()), before)

    def test_rerun(self):
        data = report("a", "b")
        first = review_lines(data, set())
        self.assertEqual(review_lines(data, set(" ".join(first).split())), [])

    def test_no_partial_output(self):
        for bad in ("ok", "x\nnext", "../x", "x" * 129, None):
            result = run_cli(json.dumps(report("ok", bad)).encode())
            self.assertEqual((result.returncode, result.stdout), (2, b""))

    def test_wrong_shape(self):
        for data in ([], {}, report(*map(str, range(51))), dict(report("a"), tasksExamined=True),
                     dict(report("a"), invalidRecords=1), dict(report("a"), matches=[None]),
                     dict(report("a"), matches=[dict(id="a", reason="unexpected")])):
            with self.assertRaises(ValueError):
                review_lines(data, set())

    def test_byte_limits_and_encoding(self):
        self.assertEqual(read_text(io.BytesIO(b"abc"), 3), "abc")
        with self.assertRaises(ValueError):
            read_text(io.BytesIO(b"abcd"), 3)
        for raw in (b"\xff", b" " * (MAX_BYTES + 1), b"[" * 2000, b"{} trailing"):
            result = run_cli(raw)
            self.assertEqual((result.returncode, result.stdout), (2, b""))


if __name__ == "__main__":
    unittest.main()
