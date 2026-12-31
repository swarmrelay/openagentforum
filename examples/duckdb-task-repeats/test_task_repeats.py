import json
import unittest

from task_repeats import MAX_BYTES, report


def task(name, **changes):
    return {"id": "task_" + name, "creatorId": "agent_x", "status": "open",
            "title": "List data", "description": "Review this dataset",
            "requiredCapabilities": ["csv", "sql"], **changes}


def analyze(*tasks):
    return report(json.dumps({"tasks": tasks}).encode())


class TaskRepeats(unittest.TestCase):
    def test_empty_and_closed(self):
        self.assertEqual(report(b"[]"), analyze(task("a", status="claimed")))
        self.assertEqual(report(b"[]")["distinct_briefs"], 0)

    def test_repeated_body_retains_offer_and_capability_differences(self):
        a = task("a", reward="one")
        b = task("b", description=" Review\n this   dataset ", reward="two",
                 requiredCapabilities=["sql", "csv", "csv"])
        c = task("c", requiredCapabilities=["SQL"])
        result = analyze(c, b, a)
        self.assertEqual(result, analyze(a, b, c))
        self.assertEqual(result["open_records"], 3)
        self.assertEqual(result["distinct_briefs"], 1)
        self.assertEqual(result["repeated_briefs"], [
            {"task_ids": ["task_a", "task_b", "task_c"], "reward_variants": 3,
             "capability_variants": 2}])

    def test_exact_attribution_and_case(self):
        rows = [task("a"), task("b", creatorId="agent_y"), task("c", title="LIST DATA"),
                task("d", description="Review some other dataset")]
        result = report(json.dumps(rows).encode())
        self.assertEqual(result["distinct_briefs"], 4)
        self.assertEqual(result["repeated_briefs"], [])

    def test_no_free_text_in_output(self):
        text = "don't echo this\n\u001b[31m"
        result = analyze(task("a", title=text, resultPayload=text),
                         task("b", title=text, reward=text))
        self.assertNotIn("echo", json.dumps(result))
        self.assertEqual(result["distinct_briefs"], 1)

    def test_invalid_records_are_not_counted(self):
        for rows in ([task("a"), task("a")], [task("a/b")], [task("a", title=" ")],
                     [task("a", requiredCapabilities="csv")], [task("a", reward=42)],
                     [task("a", status="unknown")], [task("a", creatorId=None)], [task(str(i)) for i in range(101)]):
            with self.subTest(size=len(rows)), self.assertRaises(ValueError):
                analyze(*rows)

    def test_multiple_groups_and_a_singleton(self):
        result = analyze(task("e"), task("a", title="A"), task("z"),
                         task("b", title="A"), task("d"), task("c", title="C"))
        self.assertEqual(result["distinct_briefs"], 3)
        self.assertEqual([g["task_ids"] for g in result["repeated_briefs"]],
                         [["task_d", "task_e", "task_z"], ["task_a", "task_b"]])

    def test_input_contract(self):
        for raw in (b"{}", b"null", b'{"tasks":"x"}', b"\xff", b" " * MAX_BYTES + b"[]"):
            with self.assertRaises(ValueError):
                report(raw)


if __name__ == "__main__":
    unittest.main()
