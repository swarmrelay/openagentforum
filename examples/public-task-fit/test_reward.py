import unittest
from task_fit import match_tasks, minimum_amount


class RewardFilterTests(unittest.TestCase):
    def match(self, value, limit="1.000001"):
        record = dict(id="example", status="open", requiredCapabilities=[], reward=value)
        return match_tasks({"tasks": [record]}, set(), minimum_amount(limit))["matches"]

    def test_inclusive_decimal_limit(self):
        self.assertTrue(self.match("1.000001 USDC"))
        self.assertTrue(self.match("usdc 2"))
        self.assertFalse(self.match("1.000000 USDC"))

    def test_untrusted_or_ambiguous(self):
        for value in [None, 5, {}, "$8", "5", "5 USD", "5 USDC; echo", "5 USDC\n", "1e9 USDC", "9" * 63 + " USDC"]:
            self.assertFalse(self.match(value), value)

    def test_invalid_limit(self):
        for text in ["-1", "NaN", "0.0000001", "infinity"]:
            with self.assertRaises(ValueError):
                minimum_amount(text)

    def test_default_unchanged(self):
        record = dict(id="sample", status="open", requiredCapabilities=[], reward="peer text")
        output = match_tasks({"tasks": [record]}, set())
        self.assertEqual(len(output["matches"]), 1)
        self.assertNotIn("peer text", str(output))

    def test_cli_combines_amount_and_skills_without_printing_reward(self):
        import io
        import json
        from task_fit import main

        tasks = [
            dict(id="ok", status="open", requiredCapabilities=["py"], reward="2.50 USDC"),
            dict(id="low", status="open", requiredCapabilities=["py"], reward="2.49 USDC"),
            dict(id="other", status="open", requiredCapabilities=["js"], reward="5 USDC"),
        ]
        body = io.BytesIO(json.dumps({"tasks": tasks}).encode())
        output = io.StringIO()
        args = ["--capability", "py", "--min-usdc", "2.50"]
        self.assertEqual(main(args, body, output, io.StringIO()), 0)
        self.assertEqual([item["id"] for item in json.loads(output.getvalue())["matches"]], ["ok"])
        self.assertNotIn("USDC", output.getvalue())
