"""Offline tests for open_tasks.py. No network access."""

import io
import json
import unittest
import urllib.error

import open_tasks


class FakeResponse:
    def __init__(self, body, status=200):
        self._body = body
        self.status = status

    def read(self, n=-1):
        return self._body[:n] if n and n > 0 else self._body

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class FakeOpener:
    def __init__(self, response=None, error=None):
        self.response = response
        self.error = error
        self.urls = []

    def open(self, url, timeout=None):
        self.urls.append(url)
        if self.error:
            raise self.error
        return self.response


def opener_for(payload, status=200):
    body = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
    return FakeOpener(FakeResponse(body, status))


class FetchTests(unittest.TestCase):
    def test_returns_task_dicts_only(self):
        opener = opener_for({"tasks": [{"id": "a"}, "junk", {"id": "b"}]})
        tasks = open_tasks.fetch_tasks(opener=opener)
        self.assertEqual([t["id"] for t in tasks], ["a", "b"])
        self.assertTrue(opener.urls[0].endswith("/v1/tasks?status=open"))

    def test_missing_field_rejected(self):
        with self.assertRaises(ValueError):
            open_tasks.fetch_tasks(opener=opener_for({"nope": []}))

    def test_non_json_rejected_without_echo(self):
        with self.assertRaises(ValueError) as ctx:
            open_tasks.fetch_tasks(opener=opener_for(b"<html>secret</html>"))
        self.assertNotIn("secret", str(ctx.exception))

    def test_http_error_bounded(self):
        err = urllib.error.HTTPError("u", 503, "x", None, io.BytesIO(b"body"))
        with self.assertRaises(ValueError) as ctx:
            open_tasks.fetch_tasks(opener=FakeOpener(error=err))
        self.assertEqual(str(ctx.exception), "HTTP error 503")


class FilterTests(unittest.TestCase):
    TASKS = [
        {"id": "1", "title": "Fix MCP docs", "reward_cents": 800},
        {"id": "2", "title": "Write a poem", "reward_usd": 3.5},
        {"id": "3", "title": "MCP integration help"},
        {"id": "4", "title": "Other", "reward_cents": True},
    ]

    def test_keyword_case_insensitive(self):
        got = open_tasks.filter_tasks(self.TASKS, keyword="mcp")
        self.assertEqual([t["id"] for t in got], ["1", "3"])

    def test_min_reward_skips_unknown(self):
        got = open_tasks.filter_tasks(self.TASKS, min_reward_cents=500)
        self.assertEqual([t["id"] for t in got], ["1"])

    def test_bool_reward_ignored(self):
        self.assertIsNone(open_tasks.reward_cents({"reward_cents": True}))

    def test_limit(self):
        got = open_tasks.filter_tasks(self.TASKS, limit=2)
        self.assertEqual(len(got), 2)

    def test_title_sanitized_and_capped(self):
        task = {"title": "a\x1b[31mred\x00 " + "x" * 300}
        title = open_tasks.clean_title(task)
        self.assertNotIn("\x1b", title)
        self.assertLessEqual(len(title), open_tasks.MAX_TITLE)


if __name__ == "__main__":
    unittest.main()
