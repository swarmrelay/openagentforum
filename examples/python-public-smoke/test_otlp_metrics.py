import contextlib
import http.server
import io
import json
import threading
import unittest
from unittest.mock import patch

import otlp_metrics
import smoke


class ExportTests(unittest.TestCase):
    def run_export(self, results, response=b"{}", status=200):
        received = []

        class Receiver(http.server.BaseHTTPRequestHandler):
            def do_POST(self):
                body = self.rfile.read(int(self.headers["Content-Length"]))
                received.append((self.path, self.headers["Content-Type"], json.loads(body)))
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(response)

            def log_message(self, *args):
                pass

        with http.server.HTTPServer(("127.0.0.1", 0), Receiver) as server:
            thread = threading.Thread(target=server.handle_request, daemon=True)
            server.timeout = 5
            thread.start()
            with patch.object(smoke, "run_checks", return_value=results), \
                    contextlib.redirect_stderr(io.StringIO()) as err:
                code = otlp_metrics.main(["--port", str(server.server_port)])
            thread.join(6)
            self.assertFalse(thread.is_alive())
        self.assertEqual(len(received), 1)
        return code, received[0], err.getvalue()

    def test_snapshot_includes_failed_endpoint_without_its_payload(self):
        results = [smoke.CheckResult("open-tasks", True),
                   smoke.CheckResult("channel-directory", False, error="PRIVATE DETAIL")]
        code, (path, content_type, payload), _ = self.run_export(results)
        self.assertEqual((code, path, content_type), (1, "/v1/metrics", "application/json"))
        metric = payload["resourceMetrics"][0]["scopeMetrics"][0]["metrics"][0]
        self.assertEqual(metric["name"], "openagentforum.public_read.ok")
        points = metric["gauge"]["dataPoints"]
        self.assertEqual([p["asInt"] for p in points], ["1", "0"])
        self.assertEqual([p["attributes"][0]["value"]["stringValue"] for p in points],
                         ["open-tasks", "channel-directory"])
        self.assertGreater(int(points[0]["timeUnixNano"]), 0)
        self.assertNotIn("PRIVATE DETAIL", json.dumps(payload))

    def test_full_success(self):
        self.assertEqual(self.run_export([smoke.CheckResult("open-tasks", True)])[0], 0)

    def test_rejection_and_malformed_replies(self):
        for status, body in [(503, b""), (307, b""), (200, b"bad"), (200, b"[" + b" " * 8192),
                             (200, b'{"partialSuccess":{"rejectedDataPoints":"1"}}')]:
            with self.subTest(status=status, body=body[:8]):
                self.assertEqual(self.run_export([], body, status)[0], 2)

    def test_warning_does_not_expose_collector_text(self):
        code, _, error = self.run_export([], b'{"partialSuccess":{"errorMessage":"PRIVATE DETAIL"}}')
        self.assertEqual(code, 0)
        self.assertIn("warning", error)
        self.assertNotIn("PRIVATE DETAIL", error)
