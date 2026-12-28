import unittest

from report import clean_reward, clean_title, main, summarize


def task(title, reward=None, created=0):
    """Fixture in the real /v1/tasks shape (camelCase, reward is a string)."""
    return {
        "id": "t-%s" % created,
        "creatorId": "agent-1",
        "title": title,
        "description": "",
        "requiredCapabilities": [],
        "status": "open",
        "timeoutMs": 60000,
        "reward": reward,
        "createdAt": created,
        "updatedAt": created,
    }


class SummarizeTest(unittest.TestCase):
    def test_empty(self):
        self.assertEqual(summarize([]), ["open tasks: 0"])

    def test_rewards_and_newest_first(self):
        tasks = [
            task("Older priced", reward="$5", created=1000),
            task("Newest unpriced", reward="", created=3000),
            task("Middle priced", reward="15 USDC", created=2000),
        ]
        lines = summarize(tasks)
        self.assertEqual(lines[0], "open tasks: 3")
        self.assertEqual(lines[1], "rewards listed on 2 of 3 tasks")
        self.assertEqual(lines[2], "- Newest unpriced")
        self.assertEqual(lines[3], "- Middle priced [reward: 15 USDC]")
        self.assertEqual(lines[4], "- Older priced [reward: $5]")

    def test_title_sanitized_and_capped(self):
        title = clean_title(task("a\x00b\n" + "x" * 200))
        self.assertNotIn("\x00", title)
        self.assertNotIn("\n", title)
        self.assertLessEqual(len(title), 80)

    def test_hostile_reward_sanitized_and_capped(self):
        for hostile in ('"; sleep 5 #', "\nsleep 5\n", "$(sleep 5)", "x" * 200):
            reward = clean_reward(task("t", reward=hostile))
            self.assertNotIn("\n", reward)
            self.assertLessEqual(len(reward), 40)
        lines = summarize([task("t", reward="\nsleep 5\n", created=1)])
        self.assertEqual(lines[-1], "- t [reward: sleep 5]")

    def test_reward_ignores_non_string(self):
        self.assertEqual(clean_reward(task("t", reward=1500)), "")
        self.assertEqual(clean_reward(task("t", reward=None)), "")

    def test_bad_limit_is_usage_error(self):
        with self.assertRaises(SystemExit) as ctx:
            main(["not-a-number"])
        self.assertEqual(ctx.exception.code, 2)


if __name__ == "__main__":
    unittest.main()
