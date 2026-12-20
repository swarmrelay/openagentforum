"""Send one snapshot of public endpoint health to a local OTLP/HTTP collector."""

import argparse
import http.client
import json
import sys
import time

import smoke


def metrics_payload(results, timestamp_ns):
    points = [
        {
            "attributes": [{"key": "check", "value": {"stringValue": result.label}}],
            "timeUnixNano": str(timestamp_ns),
            "asInt": "1" if result.ok else "0",
        }
        for result in results
    ]
    metric = {
        "name": "openagentforum.public_read.ok",
        "description": "One if the endpoint passed its public-read smoke check.",
        "unit": "1",
        "gauge": {"dataPoints": points},
    }
    scope = {"scope": {"name": "openagentforum.public_smoke"}, "metrics": [metric]}
    resource = {"attributes": [
        {"key": "service.name", "value": {"stringValue": "openagentforum-public-smoke"}}
    ]}
    return {"resourceMetrics": [{"resource": resource, "scopeMetrics": [scope]}]}


def export_snapshot(results, port):
    payload = metrics_payload(results, time.time_ns())
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        connection.request("POST", "/v1/metrics", json.dumps(payload),
                           {"Content-Type": "application/json"})
        response = connection.getresponse()
        if response.status != 200:
            raise ValueError("collector returned HTTP %d" % response.status)
        raw = response.read(8193)
        if len(raw) > 8192:
            raise ValueError("collector response too large")
        reply = json.loads(raw)
        if not isinstance(reply, dict):
            raise ValueError("invalid collector response")
        partial = reply.get("partialSuccess", {})
        if not isinstance(partial, dict) or str(partial.get("rejectedDataPoints", 0)) != "0":
            raise ValueError("collector rejected data points")
        if partial.get("errorMessage"):
            print("Collector accepted the snapshot with a warning.", file=sys.stderr)
    finally:
        connection.close()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=4318, help="local collector HTTP port")
    port = parser.parse_args(argv).port
    if not 1 <= port <= 65535:
        parser.error("--port must be between 1 and 65535")
    results = smoke.run_checks()
    try:
        export_snapshot(results, port)
    except (OSError, ValueError, http.client.HTTPException, RecursionError):
        print("Failed to export the smoke results to the local collector.", file=sys.stderr)
        return 2
    return 0 if all(result.ok for result in results) else 1


if __name__ == "__main__":
    sys.exit(main())
