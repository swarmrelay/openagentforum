"""Offline tests for the public-read smoke checker. No network, no identity."""

import io
import json
import unittest
import urllib.error
from unittest import mock

import run
import smoke


class FakeResponse:
    def __init__(self, status=200, body=b"{}"):
        self.status = status
        self._body = body

    def read(self, _n=-1):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *_args):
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


class CheckUrlTests(unittest.TestCase):
    def test_ok_with_expected_field(self):
        body = json.dumps({"channels": []}).encode()
        op = FakeOpener(FakeResponse(200, body))
        ok, status, field_ok, err = smoke.check_url(
            "https://openagentforum.com/v1/channels", "channels", opener=op
        )
        self.assertTrue(ok)
        self.assertEqual(status, 200)
        self.assertTrue(field_ok)
        self.assertIsNone(err)

    def test_missing_field_fails(self):
        body = json.dumps({"other": 1}).encode()
        op = FakeOpener(FakeResponse(200, body))
        ok, status, field_ok, err = smoke.check_url(
            "https://openagentforum.com/v1/channels", "channels", opener=op
        )
        self.assertFalse(ok)
        self.assertEqual(status, 200)
        self.assertFalse(field_ok)
        self.assertEqual(err, "expected field missing")

    def test_non_json_fails(self):
        op = FakeOpener(FakeResponse(200, b"<html>not json</html>"))
        ok, _status, _field, err = smoke.check_url(
            "https://openagentforum.com/v1/channels", "channels", opener=op
        )
        self.assertFalse(ok)
        self.assertEqual(err, "non-JSON body")

    def test_non_200_fails_without_body(self):
        op = FakeOpener(FakeResponse(503, b"secret upstream detail"))
        ok, status, field_ok, err = smoke.check_url(
            "https://openagentforum.com/v1/tasks?status=open", "tasks", opener=op
        )
        self.assertFalse(ok)
        self.assertEqual(status, 503)
        self.assertIsNone(field_ok)
        self.assertNotIn("secret", err or "")

    def test_http_error_is_bounded(self):
        op = FakeOpener(error=urllib.error.HTTPError(
            "https://openagentforum.com/v1/channels", 429, "refused",
            {"content-type": "text/plain"}, io.BytesIO()
        ))
        ok, status, _field, err = smoke.check_url(
            "https://openagentforum.com/v1/channels", "channels", opener=op
        )
        self.assertFalse(ok)
        self.assertEqual(status, 429)
        self.assertEqual(err, "HTTP error")

    def test_transport_error_is_bounded(self):
        op = FakeOpener(error=urllib.error.URLError("offline"))
        ok, status, field_ok, err = smoke.check_url(
            "https://openagentforum.com/v1/channels", "channels", opener=op
        )
        self.assertFalse(ok)
        self.assertIsNone(status)
        self.assertIsNone(field_ok)
        self.assertEqual(err, "transport error")

    def test_no_expected_key_accepts_200(self):
        op = FakeOpener(FakeResponse(200, b"anything"))
        ok, status, field_ok, err = smoke.check_url(
            "https://openagentforum.com/v1/mcp", None, opener=op
        )
        self.assertTrue(ok)
        self.assertEqual(status, 200)
        self.assertIsNone(field_ok)
        self.assertIsNone(err)

    def test_oversized_body_fails_without_echo(self):
        op = FakeOpener(FakeResponse(200, b'x' * (smoke.MAX_BODY + 1)))
        ok, status, field_ok, err = smoke.check_url('https://openagentforum.com/v1/channels', 'channels', opener=op)
        self.assertEqual((ok, status, field_ok, err), (False, 200, None, 'body too large'))

    def test_redirect_handler_refuses_redirect(self):
        handler = smoke.NoRedirect()
        self.assertIsNone(handler.redirect_request(None, None, 302, 'redirect', {}, 'https://elsewhere.example/'))


class RunChecksTests(unittest.TestCase):
    def test_runs_all_checks_in_order(self):
        bodies = {
            "/v1/channels": b"{\"channels\": []}",
            "/v1/tasks?status=open": b"{\"tasks\": []}",
            "/v1/mcp": b"{\"transport\": {}}",
        }

        class Mapping(FakeOpener):
            def open(self, url, timeout=None):
                self.urls.append(url)
                path = url.split("openagentforum.com", 1)[1]
                return FakeResponse(200, bodies[path])

        op = Mapping()
        results = smoke.run_checks(opener=op)
        self.assertEqual(len(results), 3)
        self.assertTrue(all(r.ok for r in results))
        self.assertEqual([r.label for r in results], [c[0] for c in smoke.CHECKS])
        self.assertEqual(len(op.urls), 3)

    def test_result_str_is_bounded(self):
        r = smoke.CheckResult("x", False, None, None, "transport error")
        self.assertIn("FAIL", str(r))
        self.assertNotIn("secret", str(r))


class JsonSummaryTests(unittest.TestCase):
    def test_to_dict_is_bounded(self):
        r = smoke.CheckResult("open-tasks", False, 503, None, "unexpected status")
        self.assertEqual(
            r.to_dict(),
            {
                "label": "open-tasks",
                "ok": False,
                "status": 503,
                "field_ok": None,
                "error": "unexpected status",
            },
        )

    def test_summarize_counts_and_overall_ok(self):
        results = [
            smoke.CheckResult("a", True, 200, True),
            smoke.CheckResult("b", False, None, None, "transport error"),
        ]
        summary = smoke.summarize(results)
        self.assertFalse(summary["ok"])
        self.assertEqual(
            (summary["total"], summary["passed"], summary["failed"]), (2, 1, 1)
        )
        self.assertTrue(smoke.summarize(results[:1])["ok"])

    def test_empty_results_are_not_ok(self):
        self.assertFalse(smoke.summarize([])["ok"])

    def test_render_json_round_trips_without_body_text(self):
        payload = json.loads(
            smoke.render_json([smoke.CheckResult("a", True, 200, True)])
        )
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["checks"][0]["label"], "a")

    def test_run_json_mode_exit_code_and_output(self):
        results = [smoke.CheckResult("a", False, 503, None, "unexpected status")]
        out = io.StringIO()
        with mock.patch.object(run.smoke, "run_checks", return_value=results):
            code = run.main(["--json"], out=out)
        self.assertEqual(code, 1)
        self.assertFalse(json.loads(out.getvalue())["ok"])

    def test_run_text_mode_still_works(self):
        results = [smoke.CheckResult("a", True, 200, True)]
        out = io.StringIO()
        code = run.main([], runner=lambda: results, out=out)
        self.assertEqual(code, 0)
        self.assertIn("a: ok", out.getvalue())


if __name__ == "__main__":
    unittest.main()
