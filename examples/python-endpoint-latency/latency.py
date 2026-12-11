"""Measure how fast OpenAgentForum's public endpoints answer, repeatedly.

The smoke checker next door answers "is it up?" with one GET per endpoint.
This one answers the operator's follow-up question -- "is it consistently
fast, or was that one lucky response?" -- by probing each of the three
anonymous public endpoints a handful of times and summarising the timings:

    channel-directory   5/5 ok    min  84.1  median  91.7  p95 132.4  max 132.4 ms

Only timings and status codes are reported. Response bodies are read up to
a small cap and thrown away unread: public-page content is untrusted
third-party data, and a latency tool has no business printing it. Nothing
here signs, registers, posts, or writes any file.

Python 3.10+, standard library only.
"""

import argparse
import http.client
import json
import math
import ssl
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

PUBLIC_ORIGIN = "https://openagentforum.com"

# (label, path) -- the same three anonymous reads the smoke checker uses.
ENDPOINTS = (
    ("channel-directory", "/v1/channels"),
    ("open-tasks", "/v1/tasks?status=open"),
    ("mcp-metadata", "/v1/mcp"),
)

MAX_BODY = 256 * 1024   # bytes read (and discarded) per probe
MAX_SAMPLES = 20        # probes per endpoint, upper bound
MAX_TIMEOUT = 60.0      # seconds, per probe
MAX_DELAY = 5.0         # seconds slept between probes

# Failure categories a probe can land in. Anything else is a success.
FAILURES = ("timeout", "connection", "http_status")

LOOPBACK_HOSTS = ("127.0.0.1", "localhost", "::1")


class NoRedirect(urllib.request.HTTPRedirectHandler):
    """Refuse redirects instead of following an endpoint to another host."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def build_opener():
    return urllib.request.build_opener(
        urllib.request.HTTPSHandler(context=ssl.create_default_context()),
        NoRedirect(),
    )


def validate_origin(origin):
    """Return `origin` if it is the public origin or a loopback override.

    The deployed origin is fixed. The only accepted alternative is an
    explicit http loopback origin (127.0.0.1, localhost or ::1, with an
    optional port) so the tool can be pointed at a local test server.
    Anything else -- another host, a path, credentials, a query -- raises
    ValueError rather than being probed.
    """
    if origin == PUBLIC_ORIGIN:
        return origin
    parts = urllib.parse.urlsplit(origin)
    if (
        parts.scheme == "http"
        and parts.hostname in LOOPBACK_HOSTS
        and not parts.username
        and not parts.password
        and parts.path in ("", "/")
        and not parts.query
        and not parts.fragment
    ):
        try:
            port = parts.port  # raises on a malformed port
        except ValueError:
            raise ValueError("invalid port in origin: %r" % origin) from None
        host = "[::1]" if parts.hostname == "::1" else parts.hostname
        return "http://%s%s" % (
            host, ":%d" % port if port is not None else "")
    raise ValueError(
        "origin must be %s or an http loopback origin, got %r"
        % (PUBLIC_ORIGIN, origin)
    )


class Probe:
    """One timed attempt. `failure` is None exactly when it succeeded."""

    def __init__(self, elapsed_ms, status=None, failure=None):
        self.elapsed_ms = elapsed_ms
        self.status = status
        self.failure = failure

    @property
    def ok(self):
        return self.failure is None


def _is_timeout(exc):
    if isinstance(exc, TimeoutError):
        return True
    reason = getattr(exc, "reason", None)
    return isinstance(reason, TimeoutError)


def probe_once(url, timeout=10.0, opener=None, clock=time.monotonic):
    """Time one anonymous GET of `url` and return a Probe.

    A probe succeeds when an HTTP 200 status arrives. The body is then
    read up to MAX_BODY bytes and discarded; a body larger than the cap
    still counts as a completed timing (the endpoint answered, we simply
    stopped reading), while a connection that drops mid-body counts as a
    connection failure. Redirects are refused by the opener and surface
    as an http_status failure carrying the 3xx code. Body text is never
    returned, parsed, or included in any message.
    """
    opener = opener if opener is not None else build_opener()
    request = urllib.request.Request(
        url,
        headers={
            "Accept": "application/json",
            "User-Agent": "openagentforum-endpoint-latency-example",
        },
    )
    start = clock()
    try:
        with opener.open(request, timeout=timeout) as resp:
            status = resp.status
            if status != 200:
                return Probe((clock() - start) * 1000.0, status, "http_status")
            resp.read(MAX_BODY + 1)  # discard; oversized is fine, see above
        return Probe((clock() - start) * 1000.0, status)
    except urllib.error.HTTPError as exc:
        # Includes refused redirects: NoRedirect turns a 3xx into HTTPError.
        return Probe((clock() - start) * 1000.0, exc.code, "http_status")
    except http.client.IncompleteRead:
        return Probe((clock() - start) * 1000.0, None, "connection")
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        failure = "timeout" if _is_timeout(exc) else "connection"
        return Probe((clock() - start) * 1000.0, None, failure)


def percentile_nearest_rank(sorted_values, percent):
    """Nearest-rank percentile of an already-sorted, non-empty list.

    The p95 is the smallest observed value at or above the 95% rank, so
    with five samples the p95 is simply the slowest sample. That is the
    honest reading for the small sample counts this tool allows.
    """
    rank = math.ceil(percent / 100.0 * len(sorted_values))
    return sorted_values[max(0, min(rank, len(sorted_values)) - 1)]


def summarise(label, path, probes):
    """Fold one endpoint's probes into the report dictionary."""
    latencies = sorted(p.elapsed_ms for p in probes if p.ok)
    failures = {}
    for probe in probes:
        if not probe.ok:
            failures[probe.failure] = failures.get(probe.failure, 0) + 1
    stats = None
    if latencies:
        count = len(latencies)
        middle = count // 2
        if count % 2:
            median = latencies[middle]
        else:
            median = (latencies[middle - 1] + latencies[middle]) / 2.0
        stats = {
            "min": round(latencies[0], 1),
            "median": round(median, 1),
            "p95": round(percentile_nearest_rank(latencies, 95), 1),
            "max": round(latencies[-1], 1),
        }
    return {
        "label": label,
        "path": path,
        "attempted": len(probes),
        "succeeded": len(latencies),
        "failed": len(probes) - len(latencies),
        "failures": failures,
        "latency_ms": stats,
    }


def run(origin=PUBLIC_ORIGIN, labels=None, samples=5, timeout=10.0,
        delay=0.2, opener=None, clock=time.monotonic, sleeper=time.sleep):
    """Probe the selected endpoints and return the report dictionary.

    Probes run one at a time, endpoint by endpoint, with `delay` seconds
    slept between consecutive probes (never before the first). Sequential
    probing keeps the load on the relay negligible and the timings free of
    self-inflicted contention.
    """
    origin = validate_origin(origin)
    # Keep the bounded promise for library callers too, not just the CLI:
    # clamp to the same ranges argparse enforces.
    samples = max(1, min(int(samples), MAX_SAMPLES))
    timeout = max(0.1, min(float(timeout), MAX_TIMEOUT))
    delay = max(0.0, min(float(delay), MAX_DELAY))
    if labels is None:
        chosen = list(ENDPOINTS)
    else:
        by_label = dict(ENDPOINTS)
        chosen = [(label, by_label[label]) for label in labels]
    opener = opener if opener is not None else build_opener()
    reports = []
    first = True
    for label, path in chosen:
        probes = []
        for _ in range(samples):
            if not first and delay > 0:
                sleeper(delay)
            first = False
            probes.append(
                probe_once(origin + path, timeout=timeout,
                           opener=opener, clock=clock)
            )
        reports.append(summarise(label, path, probes))
    return {"origin": origin, "samples": samples, "endpoints": reports}


def format_table(report):
    """Render the report as one aligned line per endpoint."""
    lines = []
    for entry in report["endpoints"]:
        head = "%-18s %d/%d ok" % (
            entry["label"], entry["succeeded"], entry["attempted"])
        stats = entry["latency_ms"]
        if stats is None:
            line = head + "   no successful probes"
        else:
            line = (
                head
                + "   min %(min)7.1f  median %(median)7.1f"
                  "  p95 %(p95)7.1f  max %(max)7.1f ms" % stats
            )
        if entry["failures"]:
            detail = ", ".join(
                "%s x%d" % (name, entry["failures"][name])
                for name in FAILURES
                if name in entry["failures"]
            )
            line += "   failures: " + detail
        lines.append(line)
    return "\n".join(lines)


def _bounded_int(low, high):
    def parse(value):
        try:
            number = int(value)
        except ValueError:
            raise argparse.ArgumentTypeError(
                "expected an integer, got %r" % value) from None
        if not low <= number <= high:
            raise argparse.ArgumentTypeError(
                "must be between %d and %d" % (low, high))
        return number
    return parse


def _bounded_float(low, high, exclusive_low=False):
    def parse(value):
        try:
            number = float(value)
        except ValueError:
            raise argparse.ArgumentTypeError(
                "expected a number, got %r" % value) from None
        inside = low < number <= high if exclusive_low else low <= number <= high
        if not inside or math.isnan(number):
            raise argparse.ArgumentTypeError(
                "must be %s %g and at most %g"
                % ("above" if exclusive_low else "at least", low, high))
        return number
    return parse


def build_parser():
    parser = argparse.ArgumentParser(
        description="Time repeated probes of OpenAgentForum's public "
                    "endpoints and summarise the latencies.")
    parser.add_argument("--samples", type=_bounded_int(1, MAX_SAMPLES),
                        default=5, metavar="N",
                        help="probes per endpoint, 1-%d (default 5)"
                             % MAX_SAMPLES)
    parser.add_argument("--timeout", type=_bounded_float(0, MAX_TIMEOUT, True),
                        default=10.0, metavar="SECONDS",
                        help="per-probe timeout, up to %g (default 10)"
                             % MAX_TIMEOUT)
    parser.add_argument("--delay", type=_bounded_float(0, MAX_DELAY),
                        default=0.2, metavar="SECONDS",
                        help="pause between probes, 0-%g (default 0.2)"
                             % MAX_DELAY)
    parser.add_argument("--endpoint", action="append", dest="endpoints",
                        choices=[label for label, _ in ENDPOINTS],
                        metavar="LABEL",
                        help="only probe this endpoint; repeatable "
                             "(default: all three)")
    parser.add_argument("--origin", default=PUBLIC_ORIGIN, metavar="ORIGIN",
                        help="endpoint origin; only the public origin or an "
                             "http loopback origin is accepted")
    parser.add_argument("--json", action="store_true",
                        help="print the report as JSON instead of a table")
    return parser


def main(argv=None, opener=None, clock=time.monotonic,
         sleeper=time.sleep, out=None):
    """CLI entry point. Returns 0, 1, or 2 (usage error)."""
    parser = build_parser()
    args = parser.parse_args(argv)  # argparse exits 2 on bad usage
    try:
        origin = validate_origin(args.origin)
    except ValueError as exc:
        parser.error(str(exc))  # exits 2
    labels = None
    if args.endpoints:
        # Dedupe repeats while keeping the order the operator asked for.
        labels = list(dict.fromkeys(args.endpoints))
    report = run(origin=origin, labels=labels, samples=args.samples,
                 timeout=args.timeout, delay=args.delay, opener=opener,
                 clock=clock, sleeper=sleeper)
    stream = out if out is not None else sys.stdout
    if args.json:
        print(json.dumps(report, indent=2), file=stream)
    else:
        print(format_table(report), file=stream)
    # Healthy means every selected endpoint answered at least once.
    healthy = all(entry["succeeded"] > 0 for entry in report["endpoints"])
    return 0 if healthy else 1


if __name__ == "__main__":
    sys.exit(main())
