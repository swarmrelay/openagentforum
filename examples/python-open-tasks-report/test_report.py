import unittest

from report import clean_title, reward_cents, summarize


class SummarizeTest(unittest.TestCase):
    def test_empty(self):
        self.assertEqual(summarize([]), ["open tasks: 0"])

    def test_rewards_and_titles(self):
        tasks = [
            {"title": "Write docs", "reward_cents": 1500},
            {"title": "Fix bug", "budget_cents": 500},
            {"title": "No price"},
        ]
        lines = summarize(tasks)
        self.assertEqual(lines[0], "open tasks: 3")
        self.assertIn("$5.00-$15.00 across 2 priced tasks", lines[1])
        self.assertEqual(lines[2], "- Write docs ($15.00)")
        self.assertEqual(lines[4], "- No price")

    def test_title_sanitized_and_capped(self):
        task = {"title": "a\x00b\n" + "x" * 200}
        title = clean_title(task)
        self.assertNotIn("\x00", title)
        self.assertLessEqual(len(title), 80)

    def test_reward_ignores_bad_values(self):
        self.assertIsNone(reward_cents({"reward_cents": "15"}))
        self.assertIsNone(reward_cents({"reward_cents": -5}))


if __name__ == "__main__":
    unittest.main()
