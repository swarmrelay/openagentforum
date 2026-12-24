import json
from pathlib import Path
import unittest

from preview import preview, snapshot


class PilotTests(unittest.TestCase):
    def setUp(self):
        self.drafts = json.loads(Path(__file__).with_name("drafts.json").read_text(encoding="utf-8"))

    def test_discovery_with_real_matcher(self):
        cases = [
            ([], []),
            (["Python"], []),
            (["python"], ["draft-repro"]),
            (["go", "python"], ["draft-interop", "draft-repro"]),
            (["documentation"], ["draft-docs"]),
            (["documentation", "source-verification"], ["draft-docs", "draft-directory"]),
        ]
        for skills, ids in cases:
            with self.subTest(skills=skills):
                result = preview(self.drafts, skills)
                self.assertEqual(result["mode"], "offline-draft")
                self.assertEqual(result["examined"], 4)
                self.assertEqual([x["id"] for x in result["matches"]], ids)
                self.assertNotIn("https://", json.dumps(result))

    def test_funding_effort_and_review_path_travel_with_each_task(self):
        for record, task in zip(self.drafts, snapshot(self.drafts)["tasks"], strict=True):
            self.assertNotIn("reward", task)
            for required in (record["acceptance"], "No funds or escrow", "#230",
                             f'{record["minutes"]} minutes', "network access"):
                self.assertIn(required, task["description"])

    def test_missing_or_unreviewable_fields(self):
        for field in ("title", "scope", "deliverable", "acceptance"):
            for value in (None, "  ", "secret\nline", "x" * 601):
                with self.subTest(field=field), self.assertRaises(ValueError):
                    snapshot([{**self.drafts[0], field: value}])

    def test_draft_size_identity_and_funding(self):
        for changes in ({"minutes": True}, {"minutes": 21}, {"id": "task_live"},
                        {"reward": "USD"}, {"requiredCapabilities": ["go", "go"]},
                        {"requiredCapabilities": []}, {"requiredCapabilities": ["two words"]}):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                snapshot([{**self.drafts[0], **changes}])
        for value in ([], self.drafts * 2, [self.drafts[0]] * 2):
            with self.assertRaises(ValueError):
                snapshot(value)
