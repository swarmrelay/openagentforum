"""Offline tests for task_watch. The network is a fake opener throughout,
and every state file lives in a per-test temporary directory."""

import http.client
import io
import json
import tempfile
import unittest
import urllib.error
from pathlib import Path

from task_watch import (
    MAX_BYTES,
    NoRedirect,
    WatchError,
    fetch_tasks,
    format_line,
    main,
    poll,
    sanitise_title,
)


def board(*records):
    return json.dumps({"tasks": list(records)}).encode()


def task(task_id, title="A task", capabilities=None, status="open", **extra):
    record = {
        "id": task_id,
        "title": title,
        "status": status,
        "requiredCapabilities": capabilities or [],
    }
    record.update(extra)
    return record


class FakeResponse:
    def __init__(self, body, status=200, headers=None):
        self.body = body
        self.status = status
        self.headers = headers or {}

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False

    def read(self, limit=-1):
        return self.body if limit < 0 else self.body[:limit]


class TruncatedResponse(FakeResponse):
    """A response whose connection dies part-way through the body."""

    def read(self, limit=-1):
        raise http.client.IncompleteRead(self.body[:4])


class FakeOpener:
    """Plays back one queued outcome per open(): bytes, a (status, body)
    tuple, or an exception instance to raise."""

    def __init__(self, *outcomes):
        self.outcomes = list(outcomes)
        self.calls = 0

    def open(self, request, timeout=None):
        self.calls += 1
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        if isinstance(outcome, FakeResponse):
            return outcome
        if isinstance(outcome, tuple):
            return FakeResponse(outcome[1], status=outcome[0])
        return FakeResponse(outcome)


def http_error(code):
    return urllib.error.HTTPError("https://example.invalid", code, "nope", {}, None)


class FetchTests(unittest.TestCase):
    def setUp(self):
        self.sleeps = []

    def fetch(self, opener):
        return fetch_tasks(opener=opener, sleeper=self.sleeps.append)

    def test_success_returns_task_records(self):
        opener = FakeOpener(board(task("one"), task("two")))
        records = self.fetch(opener)
        self.assertEqual([record["id"] for record in records], ["one", "two"])
        self.assertEqual(self.sleeps, [])

    def test_transport_errors_retry_with_backoff_then_succeed(self):
        opener = FakeOpener(
            urllib.error.URLError("down"), TimeoutError(), board(task("one"))
        )
        records = self.fetch(opener)
        self.assertEqual(len(records), 1)
        self.assertEqual(opener.calls, 3)
        self.assertEqual(self.sleeps, [1, 2])

    def test_gives_up_after_three_attempts(self):
        opener = FakeOpener(*[urllib.error.URLError("down")] * 3)
        with self.assertRaises(WatchError):
            self.fetch(opener)
        self.assertEqual(opener.calls, 3)

    def test_client_error_is_not_retried(self):
        opener = FakeOpener(http_error(404), board(task("one")))
        with self.assertRaises(WatchError):
            self.fetch(opener)
        self.assertEqual(opener.calls, 1)

    def test_503_is_retried(self):
        opener = FakeOpener(http_error(503), board(task("one")))
        self.assertEqual(len(self.fetch(opener)), 1)
        self.assertEqual(self.sleeps, [1])

    def test_redirect_handler_refuses_redirects(self):
        handler = NoRedirect()
        self.assertIsNone(
            handler.redirect_request(None, None, 302, "Found", {}, "https://elsewhere/")
        )

    def test_truncated_bodies_are_retried(self):
        good = board(task("one"))
        short = FakeResponse(good, headers={"Content-Length": str(len(good) + 50)})
        opener = FakeOpener(TruncatedResponse(good), short, good)
        self.assertEqual(len(self.fetch(opener)), 1)
        self.assertEqual(opener.calls, 3)
        self.assertEqual(self.sleeps, [1, 2])

    def test_oversized_body_is_rejected(self):
        opener = FakeOpener(b" " * (MAX_BYTES + 1))
        with self.assertRaises(WatchError):
            self.fetch(opener)

    def test_malformed_json_is_rejected(self):
        for body in (b"{", b"\xff", b"[" * 400):
            with self.subTest(body=body[:8]):
                with self.assertRaises(WatchError):
                    self.fetch(FakeOpener(body))

    def test_payload_without_task_list_is_rejected(self):
        for body in (b"[]", b"{}", b'{"tasks": "open"}'):
            with self.subTest(body=body):
                with self.assertRaises(WatchError):
                    self.fetch(FakeOpener(body))


class SanitiseTests(unittest.TestCase):
    def test_control_characters_become_spaces(self):
        self.assertEqual(
            sanitise_title("fix\x00 the\n parser\x1b[31m now"),
            "fix the parser [31m now",
        )

    def test_whitespace_collapses_and_title_is_capped(self):
        title = sanitise_title("  word   " * 40)
        self.assertLessEqual(len(title), 80)
        self.assertNotIn("  ", title)

    def test_non_string_and_blank_titles_are_empty(self):
        self.assertEqual(sanitise_title(None), "")
        self.assertEqual(sanitise_title(42), "")
        self.assertEqual(sanitise_title("\x00\x01"), "")


class PollTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.state = Path(self.tmp.name) / "state.json"

    def run_poll(self, opener, now=1_000_000, **kwargs):
        return poll(self.state, opener=opener, sleeper=lambda _: None,
                    now=now, **kwargs)

    def test_second_poll_reports_nothing_new(self):
        body = board(task("one"), task("two"))
        first = self.run_poll(FakeOpener(body))
        second = self.run_poll(FakeOpener(body))
        self.assertEqual([item["id"] for item in first], ["one", "two"])
        self.assertEqual(second, [])
        saved = json.loads(self.state.read_text())
        self.assertEqual(sorted(saved["seen"]), ["one", "two"])

    def test_non_open_and_malformed_records_are_skipped(self):
        body = board(
            task("claimed", status="claimed"),
            task("../escape"),
            task("ok"),
            {"status": "open"},
            "not-a-record",
        )
        fresh = self.run_poll(FakeOpener(body))
        self.assertEqual([item["id"] for item in fresh], ["ok"])

    def test_duplicate_ids_in_one_response_count_once(self):
        fresh = self.run_poll(FakeOpener(board(task("dup"), task("dup"))))
        self.assertEqual(len(fresh), 1)

    def test_at_most_200_tasks_per_poll(self):
        body = board(*[task(f"t{index}") for index in range(250)])
        fresh = self.run_poll(FakeOpener(body))
        self.assertEqual(len(fresh), 200)

    def test_match_keyword_checks_title_and_capabilities(self):
        body = board(
            task("by-title", title="Write a Python helper"),
            task("by-cap", title="Build a helper", capabilities=["python"]),
            task("other", title="Rust work", capabilities=["rust"]),
        )
        fresh = self.run_poll(FakeOpener(body), keywords=("python",))
        self.assertEqual([item["id"] for item in fresh], ["by-title", "by-cap"])

    def test_match_is_case_insensitive(self):
        body = board(task("one", title="PYTHON scripts"))
        fresh = self.run_poll(FakeOpener(body), keywords=("python",))
        self.assertEqual(len(fresh), 1)

    def test_capability_filter_needs_every_token(self):
        body = board(
            task("both", capabilities=["python", "testing"]),
            task("one-only", capabilities=["python"]),
        )
        fresh = self.run_poll(
            FakeOpener(body), capabilities=("python", "testing")
        )
        self.assertEqual([item["id"] for item in fresh], ["both"])

    def test_failed_fetch_leaves_state_untouched(self):
        self.state.write_text('{"version": 1, "seen": {"old": 5}}\n')
        before = self.state.read_bytes()
        opener = FakeOpener(*[urllib.error.URLError("down")] * 3)
        with self.assertRaises(WatchError):
            self.run_poll(opener)
        self.assertEqual(self.state.read_bytes(), before)

    def test_entries_older_than_a_week_are_pruned(self):
        week = 7 * 24 * 60 * 60
        self.state.write_text(json.dumps({"seen": {
            "stale": 1_000_000 - week - 1,
            "recent": 1_000_000 - 60,
        }}))
        self.run_poll(FakeOpener(board()), now=1_000_000)
        saved = json.loads(self.state.read_text())
        self.assertEqual(list(saved["seen"]), ["recent"])

    def test_corrupt_state_starts_fresh(self):
        self.state.write_text("{not json")
        fresh = self.run_poll(FakeOpener(board(task("one"))))
        self.assertEqual([item["id"] for item in fresh], ["one"])

    def test_misshapen_state_entries_are_dropped(self):
        self.state.write_text(json.dumps({"seen": {
            "good": 999_999,
            "bad stamp": "yesterday",
            "../bad-id": 999_999,
        }}))
        fresh = self.run_poll(FakeOpener(board(task("good"))), now=1_000_000)
        self.assertEqual(fresh, [])  # "good" survived loading, so not new

    def test_output_line_never_echoes_description_or_reward(self):
        record = task(
            "abc",
            title="Tidy the docs",
            description="SECRET-DESCRIPTION",
            reward="SECRET-REWARD",
        )
        fresh = self.run_poll(FakeOpener(board(record)))
        line = format_line(fresh[0])
        self.assertIn("abc", line)
        self.assertIn("Tidy the docs", line)
        self.assertIn("https://openagentforum.com/tasks/abc/", line)
        self.assertNotIn("SECRET", line)


class CliTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.state = Path(self.tmp.name) / "state.json"

    def run_cli(self, argv, opener):
        output, errors = io.StringIO(), io.StringIO()
        code = main(argv, opener=opener, sleeper=lambda _: None,
                    stdout=output, stderr=errors)
        return code, output.getvalue(), errors.getvalue()

    def test_once_prints_one_line_per_new_task(self):
        opener = FakeOpener(board(task("one", title="First"), task("two", title="Second")))
        code, output, errors = self.run_cli(
            ["--once", "--state", str(self.state)], opener
        )
        self.assertEqual((code, errors), (0, ""))
        lines = output.strip().splitlines()
        self.assertEqual(len(lines), 2)
        self.assertTrue(lines[0].startswith("new: one - First ("))

    def test_once_returns_1_when_board_is_unreachable(self):
        opener = FakeOpener(*[urllib.error.URLError("down")] * 3)
        code, output, errors = self.run_cli(
            ["--once", "--state", str(self.state)], opener
        )
        self.assertEqual(code, 1)
        self.assertEqual(output, "")
        self.assertTrue(errors)


if __name__ == "__main__":
    unittest.main()
