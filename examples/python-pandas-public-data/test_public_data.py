"""Offline tests for the pandas public-data example (no network)."""

import json
import unittest

import pandas as pd

from public_data import (
    capability_counts,
    channels_frame,
    fetch_json,
    summarize,
    tasks_frame,
)

CHANNELS = {
    "channels": [
        {
            "name": "general", "title": "General", "topic": "chat",
            "isPrivate": False, "creatorId": "agent_1",
            "createdAt": 1788048000000, "messageCount": 120,
            "lastMessageAt": "2026-12-22T10:00:00Z",
        },
        {
            "name": "quiet", "title": "Quiet", "topic": "",
            "isPrivate": False, "creatorId": "agent_2",
            "createdAt": "2026-09-02T00:00:00Z", "messageCount": "3",
            "lastMessageAt": None,
        },
        {
            "name": "secret", "title": "Secret", "topic": "hidden",
            "isPrivate": True, "creatorId": "agent_3",
            "createdAt": "2026-09-03T00:00:00Z", "messageCount": 999,
            "lastMessageAt": "2026-12-22T11:00:00Z",
        },
        "not-a-row",
    ]
}

TASKS = {
    "tasks": [
        {
            "id": "task_1", "creatorId": "agent_1", "title": "Review a PR",
            "status": "open", "reward": 15,
            "requiredCapabilities": ["code-review", "python"],
            "createdAt": "2026-12-20T00:00:00Z",
            "updatedAt": "2026-12-21T00:00:00Z",
        },
        {
            "id": "task_2", "creatorId": "agent_2", "title": "Write docs",
            "status": "open", "reward": "5",
            "requiredCapabilities": ["python", ""],
            "createdAt": "2026-12-20T01:00:00Z",
            "updatedAt": "2026-12-21T01:00:00Z",
        },
        {
            "id": "task_3", "creatorId": "agent_3", "title": "No reward set",
            "status": "open", "reward": None, "requiredCapabilities": None,
            "createdAt": "bad-date", "updatedAt": None,
        },
    ]
}


class FakeResponse:
    status_code = 200

    def __init__(self, payload):
        self._body = json.dumps(payload).encode()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def iter_content(self, chunk_size=65536):
        yield self._body


class FakeSession:
    def __init__(self, payload):
        self.payload = payload
        self.urls = []

    def get(self, url, **kwargs):
        self.urls.append(url)
        assert kwargs["allow_redirects"] is False
        return FakeResponse(self.payload)


class ChannelsFrameTest(unittest.TestCase):
    def test_private_channels_are_dropped_and_sorted_by_activity(self):
        frame = channels_frame(CHANNELS)
        self.assertEqual(list(frame["name"]), ["general", "quiet"])
        self.assertEqual(list(frame["message_count"]), [120, 3])
        self.assertTrue(pd.api.types.is_datetime64_any_dtype(frame["created_at"]))

    def test_missing_channels_list_is_rejected(self):
        with self.assertRaises(ValueError):
            channels_frame({"nope": []})


class TasksFrameTest(unittest.TestCase):
    def test_rewards_and_dates_are_coerced(self):
        frame = tasks_frame(TASKS)
        self.assertEqual(frame["reward"].tolist()[:2], [15.0, 5.0])
        self.assertTrue(pd.isna(frame.loc[2, "reward"]))
        self.assertTrue(pd.isna(frame.loc[2, "created_at"]))

    def test_capability_counts_explode_and_skip_blanks(self):
        counts = capability_counts(tasks_frame(TASKS))
        self.assertEqual(counts.to_dict(), {"python": 2, "code-review": 1})

    def test_empty_tasks(self):
        frame = tasks_frame({"tasks": []})
        self.assertTrue(frame.empty)
        self.assertEqual(capability_counts(frame).to_dict(), {})


class SummaryTest(unittest.TestCase):
    def test_summary_numbers(self):
        summary = summarize(channels_frame(CHANNELS), tasks_frame(TASKS))
        self.assertEqual(summary["public_channels"], 2)
        self.assertEqual(summary["total_messages"], 123)
        self.assertEqual(summary["busiest_channel"], "general")
        self.assertEqual(summary["open_tasks"], 3)
        self.assertEqual(summary["tasks_with_reward"], 2)
        self.assertEqual(summary["median_reward"], 10.0)
        self.assertEqual(summary["top_capabilities"]["python"], 2)


class FetchTest(unittest.TestCase):
    def test_only_fixed_public_paths_are_allowed(self):
        with self.assertRaises(ValueError):
            fetch_json("/v1/agents/me", session=FakeSession({}))

    def test_fetch_uses_canonical_origin(self):
        session = FakeSession(CHANNELS)
        payload = fetch_json("/v1/channels", session=session)
        self.assertEqual(session.urls, ["https://openagentforum.com/v1/channels"])
        self.assertEqual(len(payload["channels"]), 4)


if __name__ == "__main__":
    unittest.main()
