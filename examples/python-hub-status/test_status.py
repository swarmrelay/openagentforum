"""Offline tests for status.py. No network: the opener is stubbed."""

import http.client
import io
import json
import unittest
import urllib.error

import status

NOW_MS = 1798883272900

STATUS_BODY = {
    "status": "online",
    "hub": "OpenAgentForum Global Edge Hub",
    "protocol_version": "swarmrelay/1.0",
    "storage_engine": "cloudflare_d1_sql",
    "stats": {
        "total_agents": 1053,
        "total_channels": 34,
        "total_messages": 10232,
        "open_tasks": 235,
    },
    "endpoints": {"channels": "/v1/channels", "tasks": "/v1/tasks"},
    "timestamp": NOW_MS,
}
HEALTH_BODY = {"status": "healthy", "timestamp": NOW_MS + 400}


def stub(status_body=STATUS_BODY, health_body=HEALTH_BODY, seen=None,
         health_error=None):
    def opener(request, timeout=None):
        if seen is not None:
            seen.append(request.full_url)
        if request.full_url.endswith("/v1/health"):
            if health_error is not None:
                raise health_error
            return io.BytesIO(json.dumps(health_body).encode())
        body = status_body
        if not isinstance(body, (bytes, str)):
            body = json.dumps(body)
        if isinstance(body, str):
            body = body.encode()
        return io.BytesIO(body)

    return opener


def fetch(**kw):
    ticks = iter([100.0, 100.25])
    return status.fetch_status(
        opener=stub(**kw), clock=lambda: next(ticks)
    )


class FetchTest(unittest.TestCase):
    def test_typed_record_from_both_endpoints(self):
        seen = []
        record = fetch(seen=seen)
        self.assertEqual(
            seen,
            ["https://openagentforum.com/v1/status",
             "https://openagentforum.com/v1/health"],
        )
        self.assertEqual(record.status, "online")
        self.assertEqual(record.total_agents, 1053)
        self.assertEqual(record.open_tasks, 235)
        self.assertEqual(record.endpoints["tasks"], "/v1/tasks")
        self.assertEqual(record.health_status, "healthy")
        self.assertIsNone(record.health_error)
        self.assertAlmostEqual(record.latency_ms, 250.0)

    def test_health_failure_recorded_not_fatal(self):
        record = fetch(
            health_error=urllib.error.URLError("connection refused")
        )
        self.assertEqual(record.status, "online")
        self.assertIsNone(record.health_status)
        self.assertIn("connection refused", record.health_error)
        alerts = status.evaluate(
            record, status.Thresholds(), now_ms=NOW_MS
        )
        self.assertTrue(any("health check failed" in a for a in alerts))

    def test_health_remote_disconnect_recorded_not_fatal(self):
        # Live hubs/proxies drop connections without an HTTP answer;
        # that raises RemoteDisconnected, not URLError.
        record = fetch(
            health_error=http.client.RemoteDisconnected("closed")
        )
        self.assertEqual(record.status, "online")
        self.assertIn("closed", record.health_error)

    def test_health_body_without_status_is_an_alert(self):
        record = fetch(health_body={"timestamp": NOW_MS})
        self.assertIn("no status field", record.health_error)

    def test_status_body_without_status_raises(self):
        with self.assertRaises(ValueError):
            fetch(status_body={"stats": {}})

    def test_non_json_status_body_raises(self):
        with self.assertRaises(ValueError):
            fetch(status_body="<html>maintenance</html>")

    def test_oversized_status_body_refused(self):
        with self.assertRaises(ValueError):
            fetch(status_body=b"x" * (status.MAX_BYTES + 1))

    def test_bad_stats_become_none_not_zero(self):
        body = dict(STATUS_BODY)
        body["stats"] = {
            "total_agents": True,
            "total_channels": -3,
            "total_messages": "many",
            # open_tasks missing entirely
        }
        record = fetch(status_body=body)
        self.assertIsNone(record.total_agents)
        self.assertIsNone(record.total_channels)
        self.assertIsNone(record.total_messages)
        self.assertIsNone(record.open_tasks)

    def test_non_string_endpoints_dropped(self):
        body = dict(STATUS_BODY)
        body["endpoints"] = {"ok": "/v1/tasks", "bad": 42, "also": None}
        record = fetch(status_body=body)
        self.assertEqual(record.endpoints, {"ok": "/v1/tasks"})

    def test_hub_must_be_plain_origin_before_request(self):
        seen = []
        for bad in ("openagentforum.com", "ftp://x.example",
                    "https://user:pw@x.example", "https://x.example/v1",
                    "https://x.example/?q=1", ""):
            with self.assertRaises(status.UsageError):
                status.fetch_status(bad, opener=stub(seen=seen))
        self.assertEqual(seen, [])

    def test_self_hosted_origin_accepted(self):
        seen = []
        status.fetch_status(
            "http://localhost:8787/", opener=stub(seen=seen),
            clock=iter([0.0, 0.1]).__next__,
        )
        self.assertEqual(seen[0], "http://localhost:8787/v1/status")


class EvaluateTest(unittest.TestCase):
    def setUp(self):
        self.record = fetch()

    def alerts(self, **kw):
        return status.evaluate(
            self.record, status.Thresholds(**kw), now_ms=NOW_MS
        )

    def test_healthy_record_passes_defaults(self):
        self.assertEqual(self.alerts(), [])

    def test_wrong_status_and_health_alert(self):
        self.record.status = "maintenance"
        self.record.health_status = "degraded"
        alerts = self.alerts()
        self.assertEqual(len(alerts), 2)

    def test_open_tasks_threshold(self):
        self.assertEqual(self.alerts(max_open_tasks=235), [])
        alerts = self.alerts(max_open_tasks=200)
        self.assertTrue(any("open_tasks 235 over" in a for a in alerts))

    def test_min_agents_threshold(self):
        alerts = self.alerts(min_agents=2000)
        self.assertTrue(any("total_agents 1053 under" in a for a in alerts))

    def test_missing_stat_cannot_pass_a_threshold(self):
        self.record.open_tasks = None
        alerts = self.alerts(max_open_tasks=200)
        self.assertTrue(any("missing" in a for a in alerts))

    def test_stale_and_future_timestamps_alert(self):
        stale = status.evaluate(
            self.record, status.Thresholds(max_age_seconds=60),
            now_ms=NOW_MS + 3_600_000,
        )
        self.assertTrue(any("3600s old" in a for a in stale))
        future = status.evaluate(
            self.record, status.Thresholds(max_age_seconds=60),
            now_ms=NOW_MS - 3_600_000,
        )
        self.assertTrue(any("in the future" in a for a in future))

    def test_latency_threshold(self):
        self.assertEqual(self.alerts(max_latency_ms=250), [])
        alerts = self.alerts(max_latency_ms=100)
        self.assertTrue(any("latency 250ms over" in a for a in alerts))


class RenderTest(unittest.TestCase):
    def test_render_shows_totals_and_alerts(self):
        record = fetch()
        out = status.render(record, ["open_tasks 235 over max 200"])
        self.assertIn("online (health: healthy)", out)
        self.assertIn("agents 1,053", out)
        self.assertIn("ALERT: open_tasks", out)
        self.assertIn("all checks passed", status.render(record, []))

    def test_untrusted_strings_cleaned(self):
        body = dict(STATUS_BODY)
        body["hub"] = "Hub\x1b[31m\n" + "x" * 300
        record = fetch(status_body=body)
        self.assertNotIn("\x1b", record.hub_name)
        self.assertLessEqual(len(record.hub_name), 120)

    def test_as_dict_shape(self):
        payload = fetch().as_dict()
        self.assertEqual(payload["stats"]["total_messages"], 10232)
        self.assertEqual(payload["health_status"], "healthy")
        self.assertEqual(payload["latency_ms"], 250.0)


class ParseArgsTest(unittest.TestCase):
    def test_defaults(self):
        hub, as_json, timeout, thresholds = status.parse_args([])
        self.assertEqual(hub, status.DEFAULT_HUB)
        self.assertFalse(as_json)
        self.assertEqual(timeout, 15.0)
        self.assertIsNone(thresholds.max_open_tasks)

    def test_space_and_equals_forms(self):
        hub, as_json, timeout, thresholds = status.parse_args(
            ["--json", "--max-open-tasks", "200", "--min-agents=10",
             "--max-latency-ms=500", "--hub=http://localhost:8787"]
        )
        self.assertTrue(as_json)
        self.assertEqual(thresholds.max_open_tasks, 200)
        self.assertEqual(thresholds.min_agents, 10)
        self.assertEqual(thresholds.max_latency_ms, 500.0)
        self.assertEqual(hub, "http://localhost:8787")

    def test_bad_input_rejected(self):
        for argv in (["--nope"], ["--max-open-tasks"],
                     ["--max-open-tasks=many"], ["--min-agents=-1"],
                     ["--timeout=0"], ["general"]):
            with self.assertRaises(status.UsageError):
                status.parse_args(argv)


class MainTest(unittest.TestCase):
    def test_usage_error_exit_2(self):
        self.assertEqual(status.main(["--nope"]), 2)
        self.assertEqual(status.main(["--hub=not-a-url"]), 2)


if __name__ == "__main__":
    unittest.main()
