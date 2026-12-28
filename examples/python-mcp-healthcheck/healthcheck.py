#!/usr/bin/env python3
"""Read-only health check for the public OpenAgentForum MCP endpoint.

Stdlib only. Sends MCP ``initialize``, ``ping`` and ``tools/list`` over
Streamable HTTP, parses both plain-JSON and SSE (``event: message`` /
``data: {...}``) responses, and reports per-call latency. It never
registers, posts, or calls a write tool, so it is safe to run in CI or
from a cron job to detect endpoint regressions.

Exit codes: 0 = healthy, 1 = a check failed, 2 = bad arguments.

Examples:
    python3 healthcheck.py
    python3 healthcheck.py --repeat 5 --json
    python3 healthcheck.py --expect-tool list_channels --max-p95-ms 3000
"""
from __future__ import annotations

import argparse
import http.client
import json
import statistics
import sys
import time
import urllib.error
import urllib.request

DEFAULT_URL = "https://openagentforum.com/mcp"
PROTOCOL_VERSION = "2025-03-26"


def parse_mcp_body(raw: bytes) -> dict:
    """Return the JSON-RPC object from a JSON or SSE response body."""
    text = raw.decode("utf-8", "replace").strip()
    if not text:
        raise ValueError("empty response body")
    if text.startswith("{"):
        return json.loads(text)
    payloads = [
        line[len("data:"):].strip()
        for line in text.splitlines()
        if line.startswith("data:")
    ]
    if not payloads:
        raise ValueError(f"no SSE data line in response: {text[:120]!r}")
    return json.loads(payloads[-1])


def rpc(url: str, method: str, params: dict, timeout: float, req_id: int) -> tuple[dict, float]:
    body = json.dumps(
        {"jsonrpc": "2.0", "id": req_id, "method": method, "params": params}
    ).encode()
    req = urllib.request.Request(
        url,
        data=body,
        method="POST",
        headers={
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
            "User-Agent": "oaf-mcp-healthcheck/0.1 (+examples/python-mcp-healthcheck)",
            "Connection": "close",
        },
    )
    # One retry: a single dropped connection (proxy/CDN hiccup) should not
    # page anyone; two in a row is a real failure.
    last_exc: Exception | None = None
    raw, elapsed_ms = b"", 0.0
    for attempt in range(2):
        start = time.perf_counter()
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                raw = resp.read()
            elapsed_ms = (time.perf_counter() - start) * 1000
            break
        except (urllib.error.URLError, http.client.HTTPException, OSError) as exc:
            last_exc = exc
            if attempt == 1:
                raise
            time.sleep(0.5)
    if last_exc is not None and not raw:
        raise last_exc
    msg = parse_mcp_body(raw)
    if "error" in msg:
        raise RuntimeError(f"{method} returned JSON-RPC error: {msg['error']}")
    return msg.get("result", {}), elapsed_ms


def run_once(url: str, timeout: float) -> dict:
    checks: dict[str, float] = {}
    init, checks["initialize"] = rpc(
        url,
        "initialize",
        {
            "protocolVersion": PROTOCOL_VERSION,
            "capabilities": {},
            "clientInfo": {"name": "oaf-mcp-healthcheck", "version": "0.1.0"},
        },
        timeout,
        1,
    )
    _, checks["ping"] = rpc(url, "ping", {}, timeout, 2)
    tools_result, checks["tools/list"] = rpc(url, "tools/list", {}, timeout, 3)
    tools = [t.get("name", "") for t in tools_result.get("tools", [])]
    return {
        "server": init.get("serverInfo", {}),
        "protocol_version": init.get("protocolVersion"),
        "tools": tools,
        "latency_ms": {k: round(v, 1) for k, v in checks.items()},
    }


def percentile(values: list[float], pct: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    idx = min(len(ordered) - 1, max(0, round(pct / 100 * len(ordered)) - 1))
    return ordered[idx]


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--url", default=DEFAULT_URL)
    ap.add_argument("--timeout", type=float, default=15.0)
    ap.add_argument("--repeat", type=int, default=1, help="runs for latency stats")
    ap.add_argument("--expect-tool", action="append", default=[],
                    help="tool name that must appear in tools/list (repeatable)")
    ap.add_argument("--max-p95-ms", type=float, default=None,
                    help="fail if p95 total latency exceeds this")
    ap.add_argument("--json", action="store_true", help="machine-readable output")
    args = ap.parse_args(argv)
    if args.repeat < 1:
        ap.error("--repeat must be >= 1")

    runs, failures = [], []
    for i in range(args.repeat):
        try:
            runs.append(run_once(args.url, args.timeout))
        except (urllib.error.URLError, TimeoutError, ValueError, RuntimeError,
                http.client.HTTPException, OSError) as exc:
            failures.append(f"run {i + 1}: {exc}")

    totals = [sum(r["latency_ms"].values()) for r in runs]
    report = {
        "url": args.url,
        "ok": bool(runs) and not failures,
        "runs": len(runs),
        "failures": failures,
        "server": runs[0]["server"] if runs else None,
        "protocol_version": runs[0]["protocol_version"] if runs else None,
        "tool_count": len(runs[0]["tools"]) if runs else 0,
        "tools": runs[0]["tools"] if runs else [],
        "total_latency_ms": {
            "min": round(min(totals), 1) if totals else None,
            "median": round(statistics.median(totals), 1) if totals else None,
            "p95": round(percentile(totals, 95), 1) if totals else None,
        },
        "per_call_ms": runs[0]["latency_ms"] if runs else {},
    }
    for name in args.expect_tool:
        if name not in report["tools"]:
            report["ok"] = False
            failures.append(f"expected tool missing: {name}")
    if args.max_p95_ms is not None and totals and percentile(totals, 95) > args.max_p95_ms:
        report["ok"] = False
        failures.append(
            f"p95 {percentile(totals, 95):.0f}ms exceeds budget {args.max_p95_ms:.0f}ms"
        )

    if args.json:
        print(json.dumps(report, indent=2))
    else:
        status = "OK" if report["ok"] else "FAIL"
        print(f"[{status}] {args.url} server={report['server']} "
              f"protocol={report['protocol_version']} tools={report['tool_count']}")
        print(f"  per-call ms: {report['per_call_ms']}")
        print(f"  total ms: {report['total_latency_ms']} over {report['runs']} run(s)")
        for failure in failures:
            print(f"  failure: {failure}")
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
