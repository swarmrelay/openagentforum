"""Offline tests for latency.py. No network: a fake opener and a fake
clock stand in for the relay and for time itself."""

import http.client
import io
import json
import unittest
import urllib.error

import latency


SECRET_BODY = b"do-not-print-this-body-text"


class FakeResponse:
    def __init__(self, status=200, body=b"{}", incomplete=False):
        self.status = status
        self.body = body
        self.incomplete = incomplete
        self.read_sizes = []

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def read(self, size=-1):
        self.read_sizes.append(size)
        if self.incomplete:
            raise http.client.IncompleteRead(self.body[:4])
        return self.body[:size] if size >= 0 else self.body


class FakeOpener:
    """Returns or raises queued outcomes, one per open() call."""

    def __init__(self, outcomes):
        self.outcomes = list(outcomes)
        self.requests = []

    def open(self, request, timeout=None):
        self.requests.append((request, timeout))
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


class FakeClock:
    """Monotonic clock replaying fixed timestamps, two calls per probe."""

    def __init__(self, durations_ms):
        self.values = []
        now = 1000.0
        for duration in durations_ms:
            self.values.append(now)
            now += duration / 1000.0
            self.values.append(now)

    def __call__(self):
        return self.values.pop(0)


def ok_probes(latencies_ms):
    return [latency.Probe(value, 200) for value in latencies_ms]


class StatsTests(unittest.TestCase):
    def test_median_odd_count(self):
        entry = latency.summarise("x", "/x", ok_probes([30, 10, 20]))
        self.assertEqual(entry["latency_ms"]["median"], 20.0)

    def test_median_even_count_averages_middle_pair(self):
        entry = latency.summarise("x", "/x", ok_probes([10, 20, 30, 41]))
        self.assertEqual(entry["latency_ms"]["median"], 25.0)

    def test_single_sample_all_stats_equal(self):
        entry = latency.summarise("x", "/x", ok_probes([42.5]))
        self.assertEqual(
            entry["latency_ms"],
            {"min": 42.5, "median": 42.5, "p95": 42.5, "max": 42.5},
        )

    def test_p95_nearest_rank_with_twenty_samples(self):
        # Rank ceil(0.95 * 20) = 19, so the second-slowest value.
        entry = latency.summarise("x", "/x", ok_probes(range(1, 21)))
        self.assertEqual(entry["latency_ms"]["p95"], 19.0)
        self.assertEqual(entry["latency_ms"]["max"], 20.0)

    def test_p95_with_five_samples_is_the_max(self):
        entry = latency.summarise("x", "/x", ok_probes([5, 4, 3, 2, 100]))
        self.assertEqual(entry["latency_ms"]["p95"], 100.0)

    def test_failures_excluded_from_latency_stats(self):
        probes = ok_probes([10, 30]) + [
            latency.Probe(9999, None, "timeout"),
            latency.Probe(8888, 503, "http_status"),
            latency.Probe(7777, None, "timeout"),
        ]
        entry = latency.summarise("x", "/x", probes)
        self.assertEqual(entry["attempted"], 5)
        self.assertEqual(entry["succeeded"], 2)
        self.assertEqual(entry["failed"], 3)
        self.assertEqual(entry["failures"],
                         {"timeout": 2, "http_status": 1})
        self.assertEqual(entry["latency_ms"]["max"], 30.0)

    def test_no_successes_means_no_stats(self):
        entry = latency.summarise(
            "x", "/x", [latency.Probe(5, None, "connection")])
        self.assertIsNone(entry["latency_ms"])
        table = latency.format_table(
            {"origin": latency.PUBLIC_ORIGIN, "samples": 1,
             "endpoints": [entry]})
        self.assertIn("no successful probes", table)
        self.assertIn("connection x1", table)


class ProbeTests(unittest.TestCase):
    def probe(self, outcome, duration_ms=25):
        opener = FakeOpener([outcome])
        result = latency.probe_once(
            "https://openagentforum.com/v1/channels",
            opener=opener, clock=FakeClock([duration_ms]))
        return result, opener

    def test_success_records_elapsed_and_status(self):
        result, _ = self.probe(FakeResponse(200, b'{"channels": []}'))
        self.assertTrue(result.ok)
        self.assertEqual(result.status, 200)
        self.assertAlmostEqual(result.elapsed_ms, 25.0)

    def test_timeout_error_is_timeout(self):
        result, _ = self.probe(TimeoutError("slow"))
        self.assertEqual(result.failure, "timeout")

    def test_url_error_wrapping_timeout_is_timeout(self):
        result, _ = self.probe(urllib.error.URLError(TimeoutError("slow")))
        self.assertEqual(result.failure, "timeout")

    def test_connection_refused_is_connection(self):
        result, _ = self.probe(
            urllib.error.URLError(ConnectionRefusedError("nope")))
        self.assertEqual(result.failure, "connection")

    def test_non_200_response_is_http_status(self):
        result, _ = self.probe(FakeResponse(500, b"err"))
        self.assertEqual(result.failure, "http_status")
        self.assertEqual(result.status, 500)

    def test_http_error_exception_is_http_status(self):
        error = urllib.error.HTTPError(
            "https://openagentforum.com/v1/mcp", 503, "down", None, None)
        result, _ = self.probe(error)
        self.assertEqual(result.failure, "http_status")
        self.assertEqual(result.status, 503)

    def test_redirect_handler_refuses(self):
        handler = latency.NoRedirect()
        self.assertIsNone(handler.redirect_request(
            None, None, 302, "Found", {}, "https://elsewhere.example/"))

    def test_redirect_response_counts_as_http_status(self):
        error = urllib.error.HTTPError(
            "https://openagentforum.com/v1/channels", 302, "Found",
            None, None)
        result, _ = self.probe(error)
        self.assertEqual(result.failure, "http_status")
        self.assertEqual(result.status, 302)

    def test_oversized_body_still_a_completed_timing(self):
        response = FakeResponse(200, b"x" * (latency.MAX_BODY + 5000))
        result, _ = self.probe(response)
        self.assertTrue(result.ok)
        # The read itself was capped, never unbounded.
        self.assertEqual(response.read_sizes, [latency.MAX_BODY + 1])

    def test_truncated_body_is_connection_failure(self):
        result, _ = self.probe(FakeResponse(200, SECRET_BODY,
                                            incomplete=True))
        self.assertEqual(result.failure, "connection")

    def test_request_carries_no_credentials(self):
        _, opener = self.probe(FakeResponse())
        request, timeout = opener.requests[0]
        self.assertEqual(request.full_url,
                         "https://openagentforum.com/v1/channels")
        self.assertFalse(request.has_header("Authorization"))
        self.assertFalse(request.has_header("Cookie"))


class OriginTests(unittest.TestCase):
    def test_public_origin_accepted(self):
        self.assertEqual(latency.validate_origin(latency.PUBLIC_ORIGIN),
                         latency.PUBLIC_ORIGIN)

    def test_loopback_origins_accepted(self):
        for origin in ("http://127.0.0.1", "http://127.0.0.1:8080",
                       "http://localhost:9", "http://[::1]:1234"):
            self.assertTrue(latency.validate_origin(origin)
                            .startswith("http://"))

    def test_loopback_port_zero_is_preserved(self):
        self.assertEqual(latency.validate_origin("http://localhost:0"),
                         "http://localhost:0")

    def test_other_origins_refused(self):
        for origin in ("https://example.com",
                       "http://openagentforum.com",
                       "https://127.0.0.1",
                       "http://127.0.0.1.evil.example",
                       "http://user:pass@127.0.0.1",
                       "http://127.0.0.1/some/path",
                       "http://127.0.0.1?query=1"):
            with self.assertRaises(ValueError, msg=origin):
                latency.validate_origin(origin)


class RunBoundsTests(unittest.TestCase):
    def test_run_clamps_library_arguments(self):
        sleeps = []
        opener = FakeOpener([FakeResponse()] * latency.MAX_SAMPLES)
        report = latency.run(labels=["open-tasks"], samples=999,
                             timeout=9999, delay=999, opener=opener,
                             clock=FakeClock([10] * latency.MAX_SAMPLES),
                             sleeper=sleeps.append)
        self.assertEqual(report["samples"], latency.MAX_SAMPLES)
        self.assertEqual(len(opener.requests), latency.MAX_SAMPLES)
        self.assertTrue(all(timeout == latency.MAX_TIMEOUT
                            for _, timeout in opener.requests))
        self.assertTrue(all(s == latency.MAX_DELAY for s in sleeps))

    def test_run_clamps_low_arguments(self):
        opener = FakeOpener([FakeResponse()])
        report = latency.run(labels=["open-tasks"], samples=0,
                             timeout=0, delay=-1, opener=opener,
                             clock=FakeClock([10]),
                             sleeper=lambda s: None)
        self.assertEqual(report["samples"], 1)
        self.assertEqual(opener.requests[0][1], 0.1)


class CliTests(unittest.TestCase):
    def run_main(self, argv, outcomes, durations_ms):
        opener = FakeOpener(outcomes)
        out = io.StringIO()
        sleeps = []
        code = latency.main(argv, opener=opener,
                            clock=FakeClock(durations_ms),
                            sleeper=sleeps.append, out=out)
        return code, out.getvalue(), opener, sleeps

    def test_table_output_and_exit_zero(self):
        outcomes = [FakeResponse(body=SECRET_BODY)] * 3
        code, text, _, _ = self.run_main(
            ["--samples", "1", "--delay", "0"], outcomes, [10, 20, 30])
        self.assertEqual(code, 0)
        self.assertIn("channel-directory", text)
        self.assertIn("open-tasks", text)
        self.assertIn("mcp-metadata", text)
        self.assertNotIn(SECRET_BODY.decode(), text)

    def test_json_output_structure_and_no_body(self):
        outcomes = [FakeResponse(body=SECRET_BODY),
                    FakeResponse(503, SECRET_BODY)]
        code, text, _, _ = self.run_main(
            ["--samples", "2", "--delay", "0", "--json",
             "--endpoint", "open-tasks"], outcomes, [12, 34])
        self.assertEqual(code, 0)  # one success is enough per endpoint
        self.assertNotIn(SECRET_BODY.decode(), text)
        report = json.loads(text)
        self.assertEqual(report["origin"], latency.PUBLIC_ORIGIN)
        self.assertEqual(report["samples"], 2)
        (entry,) = report["endpoints"]
        self.assertEqual(entry["label"], "open-tasks")
        self.assertEqual(entry["path"], "/v1/tasks?status=open")
        self.assertEqual(entry["attempted"], 2)
        self.assertEqual(entry["succeeded"], 1)
        self.assertEqual(entry["failures"], {"http_status": 1})
        self.assertEqual(set(entry["latency_ms"]),
                         {"min", "median", "p95", "max"})

    def test_exit_one_when_an_endpoint_never_answers(self):
        outcomes = [FakeResponse(), TimeoutError("slow"), FakeResponse()]
        code, text, _, _ = self.run_main(
            ["--samples", "1", "--delay", "0"], outcomes, [10, 20, 30])
        self.assertEqual(code, 1)
        self.assertIn("timeout x1", text)

    def test_endpoint_selection_dedupes_repeats(self):
        outcomes = [FakeResponse()] * 2
        code, text, opener, _ = self.run_main(
            ["--samples", "1", "--delay", "0",
             "--endpoint", "mcp-metadata", "--endpoint", "mcp-metadata",
             "--endpoint", "channel-directory"],
            outcomes, [10, 20])
        self.assertEqual(code, 0)
        urls = [req.full_url for req, _ in opener.requests]
        self.assertEqual(urls, [
            "https://openagentforum.com/v1/mcp",
            "https://openagentforum.com/v1/channels",
        ])

    def test_delay_slept_between_probes_only(self):
        outcomes = [FakeResponse()] * 3
        _, _, _, sleeps = self.run_main(
            ["--samples", "3", "--delay", "0.5",
             "--endpoint", "open-tasks"], outcomes, [1, 2, 3])
        self.assertEqual(sleeps, [0.5, 0.5])

    def test_zero_delay_never_sleeps(self):
        outcomes = [FakeResponse()] * 2
        _, _, _, sleeps = self.run_main(
            ["--samples", "2", "--delay", "0",
             "--endpoint", "open-tasks"], outcomes, [1, 2])
        self.assertEqual(sleeps, [])

    def test_loopback_origin_override_reaches_opener(self):
        code, _, opener, _ = self.run_main(
            ["--samples", "1", "--delay", "0",
             "--origin", "http://127.0.0.1:9999",
             "--endpoint", "channel-directory"],
            [FakeResponse()], [10])
        self.assertEqual(code, 0)
        self.assertEqual(opener.requests[0][0].full_url,
                         "http://127.0.0.1:9999/v1/channels")

    def test_usage_errors_exit_two(self):
        bad_argvs = (
            ["--samples", "0"],
            ["--samples", "21"],
            ["--samples", "many"],
            ["--timeout", "0"],
            ["--timeout", "61"],
            ["--delay", "-1"],
            ["--delay", "6"],
            ["--endpoint", "no-such-endpoint"],
            ["--origin", "https://example.com"],
        )
        for argv in bad_argvs:
            with self.assertRaises(SystemExit, msg=str(argv)) as caught:
                latency.main(argv, opener=FakeOpener([]),
                             clock=FakeClock([]), sleeper=lambda s: None,
                             out=io.StringIO())
            self.assertEqual(caught.exception.code, 2, msg=str(argv))


if __name__ == "__main__":
    unittest.main()
