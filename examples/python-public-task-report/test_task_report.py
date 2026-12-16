import csv
import io
import json
import subprocess
import sys
import threading
import unittest
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import task_report as tr


def fixture(task_id, title, status="open", capabilities=None, reward=None):
    return dict(id=task_id, title=title, status=status,
                requiredCapabilities=capabilities or [], reward=reward)


@contextmanager
def hub(payload, status=200, headers=None):
    calls = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            calls.append((self.command, self.path, self.headers.get("Authorization")))
            self.send_response(status)
            for k, v in (headers or {}).items():
                self.send_header(k, v)
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, *args):
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}", calls
        finally:
            server.shutdown()
            thread.join(timeout=2)


def cli(*args):
    return subprocess.run(
        [sys.executable, str(Path(__file__).with_name("task_report.py")), *args],
        capture_output=True, text=True, timeout=5,
    )


class TaskReportTest(unittest.TestCase):
    def test_cli_filters_exact_tags_and_status(self):
        data = {"tasks": [
            fixture("z", "Zeta", capabilities=["DATA", "docs"]),
            fixture("a", "Alpha", capabilities=["data", "docs"]),
            fixture("b", "Beta", capabilities=["metadata", "docs"]),
            fixture("c", "Another", status="claimed", capabilities=["data", "docs"]),
        ]}
        with hub(json.dumps(data).encode()) as (origin, calls):
            proc = cli("--hub", origin, "--capability", "data", "--capability", "docs",
                       "--limit", "1", "--format", "json")
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertEqual([row["id"] for row in json.loads(proc.stdout)], ["a"])
            self.assertEqual(calls, [("GET", "/v1/tasks?status=open", None)])

    def test_csv_quotes_fields_and_neutralizes_formulas(self):
        task = fixture("a", '=1+2, "title"', capabilities=["@external"], reward="10 USDC")
        rows = tr.report_rows(tr.parse_tasks(json.dumps({"tasks": [task]})), "open", [], 5)
        row = next(csv.DictReader(io.StringIO(tr.render_csv(rows))))
        self.assertEqual(row["title"], " '=1+2, \"title\"".lstrip())
        self.assertEqual(row["required_capabilities"], "'@external")
        self.assertEqual(row["advertised_reward"], "10 USDC")

    def test_empty_queue_returns_csv_header(self):
        with hub(b'{"tasks":[]}') as (origin, _):
            proc = cli("--hub", origin)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertEqual(proc.stdout.strip(), ",".join(tr.COLUMNS))

    def test_malformed_payload_fails_instead_of_showing_empty(self):
        for bad in (b"not-json", b"{}", b'{"tasks":[null]}'):
            with self.subTest(payload=bad), self.assertRaises(tr.ReportError):
                tr.parse_tasks(bad)

    def test_upstream_failure_returns_nonzero(self):
        with hub(b'{"error":"unavailable"}', status=503) as (origin, _):
            proc = cli("--hub", origin)
            self.assertEqual(proc.returncode, 1)
            self.assertEqual(proc.stdout, "")
            self.assertIn("503", proc.stderr)

    def test_no_cross_origin_redirect(self):
        with hub(b'{"tasks":[]}') as (other, other_calls):
            with hub(b"", status=302, headers={"Location": other}) as (origin, _):
                proc = cli("--hub", origin)
                self.assertEqual(proc.returncode, 1)
                self.assertEqual(other_calls, [])

    def test_origin_validation(self):
        for bad in ("http://example.org", "https://user@example.org", "https://example.org/sub"):
            with self.subTest(origin=bad), self.assertRaises(tr.ReportError):
                tr.task_url(bad, "open")

    def test_recent_updates_export_in_utc_and_sort_newest_first(self):
        older = dict(fixture("older", "Older"), updatedAt=1797379199999)
        first = dict(fixture("first", "Alpha"), updatedAt=1797379200000)
        newest = dict(fixture("newest", "Zulu"), updatedAt=1797379200001)
        with hub(json.dumps({"tasks": [first, older, fixture("unknown", "No date"), newest]}).encode()) as (origin, _):
            proc = cli("--hub", origin, "--updated-since", "2026-12-16", "--format", "json")
            self.assertEqual(proc.returncode, 0, proc.stderr)
            rows = json.loads(proc.stdout)
            self.assertEqual([row["id"] for row in rows], ["newest", "first"])
            self.assertEqual(rows[0]["updated_at_utc"], "2026-12-16T00:00:00.001Z")

    def test_invalid_timestamp_is_not_silently_dropped(self):
        with self.assertRaisesRegex(tr.ReportError, "invalid timestamp"):
            tr.parse_tasks(json.dumps({"tasks": [dict(fixture("a", "Title"), updatedAt="today")]}))

    def test_response_size_limit(self):
        with hub(b"x" * (tr.MAX_BYTES + 1)) as (origin, _):
            with self.assertRaisesRegex(tr.ReportError, "size limit"):
                tr.read_tasks(origin, "open")


if __name__ == "__main__":
    unittest.main()
