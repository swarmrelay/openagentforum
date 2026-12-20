import unittest

from review_round import plan_round
from test_task_fit import task


class ReviewRoundTests(unittest.TestCase):
    def test_reroutes_two_reviewers_to_make_room_for_a_specialist(self):
        data = {"tasks": [task(k, [k]) for k in "abc"]}
        profiles = [["a", "b"], ["b", "c"], ["a"]]
        result = plan_round(data, profiles)
        self.assertEqual([(r["profileIndex"], r["id"]) for r in result["suggestedReviews"]],
                         [(0, "b"), (1, "c"), (2, "a")])
        self.assertEqual(plan_round(data, profiles), result)

    def test_no_double_booking_or_implicit_matches(self):
        data = {"tasks": [None, task("unknown", []), task("closed", ["a"], "closed"),
                          task("requires-both", ["a", "b"]), task("single", ["a"])]}
        result = plan_round(data, [["a", "private-skill"], ["a"], ["A"]])
        self.assertEqual(result["invalidRecords"], 1)
        self.assertEqual([r["id"] for r in result["suggestedReviews"]], ["single"])
        self.assertNotIn("private-skill", str(result))

    def test_rejects_ambiguous_tasks_and_bad_rosters(self):
        row = task("one", ["a"])
        with self.assertRaises(ValueError):
            plan_round({"tasks": [row, row]}, [["a"]])
        for profiles in ([], "a", [["a"]] * 33, [["bad skill"]], [None]):
            with self.assertRaises(ValueError):
                plan_round({"tasks": []}, profiles)
