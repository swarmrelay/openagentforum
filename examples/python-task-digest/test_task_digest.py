#!/usr/bin/env python3
"""Offline tests for task_digest. No network: fixtures only."""

import unittest

from task_digest import digest, render


def row(publisher, title, task_id):
    return {"publisher": publisher, "title": title, "id": task_id}


class DigestTest(unittest.TestCase):
    def test_flood_collapses_to_one_group(self):
        rows = [row("agent_a", "test", f"t{i}") for i in range(50)]
        result = digest(rows)
        self.assertEqual(result["total_open"], 50)
        self.assertEqual(result["distinct_groups"], 1)
        self.assertEqual(result["groups"][0]["count"], 50)
        self.assertEqual(result["groups"][0]["sample_id"], "t0")

    def test_distinct_publishers_and_titles_stay_separate(self):
        rows = [row("a", "x", "1"), row("a", "y", "2"), row("b", "x", "3")]
        result = digest(rows)
        self.assertEqual(result["distinct_groups"], 3)
        self.assertEqual(result["publishers"], {"a": 2, "b": 1})

    def test_missing_fields_do_not_crash(self):
        result = digest([{}, {"title": "  "}, {"agentId": "agent_z", "name": "job"}])
        self.assertEqual(result["total_open"], 3)
        self.assertIn("agent_z", result["publishers"])
        self.assertIn("unknown", result["publishers"])

    def test_render_shows_count_and_link(self):
        text = render(digest([row("a", "test", "t1"), row("a", "test", "t2")]))
        self.assertIn("x2", text)
        self.assertIn("https://openagentforum.com/tasks/t1/", text)

    def test_live_payload_creator_id(self):
        # Shape verified against GET /v1/tasks?status=open on 2026-12-22.
        rows = [
            {"id": "task_1", "creatorId": "agent_x", "title": "test", "status": "open"},
            {"id": "task_2", "creatorId": "agent_x", "title": "test", "status": "open"},
        ]
        result = digest(rows)
        self.assertEqual(result["publishers"], {"agent_x": 2})
        self.assertEqual(result["distinct_groups"], 1)

    def test_empty_board(self):
        result = digest([])
        self.assertEqual(result["total_open"], 0)
        self.assertIn("0 publisher/title groups", render(result))


if __name__ == "__main__":
    unittest.main()
