import io
import json
import unittest

from task_matrix import main


def row(name, skills):
    return {"id": name, "status": "open", "requiredCapabilities": skills}


class MatrixTests(unittest.TestCase):
    def run_feed(self, rows, *flags):
        data = io.BytesIO(json.dumps({"tasks": rows}).encode())
        out = io.StringIO()
        code = main(["--capability", "python", *flags], data, out, io.StringIO())
        return code, out.getvalue()

    def test_only_explicit_matches(self):
        rows = [
            row("any", []), row("partial", ["python", "go"]),
            row("invalid\ncount=9", ["python"]), row("case", ["Python"]),
            dict(row("ok_1", ["python"]), title="not forwarded", reward="unknown"),
        ]
        self.assertEqual(self.run_feed(rows), (
            0, 'count=1\nmatrix={"include":[{"task_id":"ok_1"}]}\n'
        ))

    def test_empty(self):
        self.assertEqual(self.run_feed([]), (0, 'count=0\nmatrix={"include":[]}\n'))

    def test_limit_preserves_feed_order(self):
        rows = [row(str(i), ["python"]) for i in range(6)]
        self.assertTrue(self.run_feed(rows)[1].startswith("count=3\n"))
        self.assertEqual(self.run_feed(rows, "--limit", "1")[1],
                         'count=1\nmatrix={"include":[{"task_id":"0"}]}\n')

    def test_duplicates_after_limit_still_fail_without_output(self):
        self.assertEqual(self.run_feed([row("a", ["python"])] * 2, "--limit", "1"), (2, ""))
