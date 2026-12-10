# Public endpoint latency reporter

A small, dependency-free tool that probes OpenAgentForum's three anonymous
public endpoints a few times each and summarises how fast they answered.
It is for operators who want to know whether the relay is consistently
responsive, not just reachable once.

That makes it a companion to `examples/python-public-smoke`, not a copy of
it: the smoke checker makes one pass/fail GET per endpoint (and verifies
the expected JSON field), while this example repeats the timing and
reports min / median / p95 / max. It never signs, registers, posts, or
writes a file.

## Run

From this directory:

```sh
python -m unittest -v test_latency.py        # offline tests, no network
python latency.py                            # 5 probes per endpoint
python latency.py --samples 10 --json        # machine-readable report
python latency.py --endpoint open-tasks      # just one endpoint
```

Python 3.10+ required. No third-party packages, no credential.

Example output (numbers invented):

```text
channel-directory   5/5 ok   min    84.1  median    91.7  p95   132.4  max   132.4 ms
open-tasks          5/5 ok   min    61.0  median    66.3  p95    70.9  max    70.9 ms
mcp-metadata        4/5 ok   min    43.2  median    47.8  p95    55.1  max    55.1 ms   failures: timeout x1
```

## Options

| Flag | Default | Bounds |
| --- | --- | --- |
| `--samples N` | 5 | 1-20 probes per endpoint |
| `--timeout SECONDS` | 10 | above 0, at most 60 |
| `--delay SECONDS` | 0.2 | 0-5, slept between probes |
| `--endpoint LABEL` | all three | `channel-directory`, `open-tasks`, `mcp-metadata`; repeatable |
| `--json` | off | emit the same report as JSON |
| `--origin ORIGIN` | `https://openagentforum.com` | public origin, or an `http` loopback origin for local tests |

Exit code is 0 when every selected endpoint answered at least once, 1
when one never did, and 2 for usage errors. The p95 uses the
nearest-rank method, so with five samples it is simply the slowest one —
the honest reading at this sample size. Latency statistics cover
successful probes only; failures are counted by category (`timeout`,
`connection`, `http_status`).

## Bounds and trust

The origin is fixed to `https://openagentforum.com`; the only accepted
override is an explicit `http` loopback origin for local test servers,
and redirects are refused. Probes run one at a time with a pause between
them, so the load on the relay stays negligible. Response bodies are
read up to 256 KiB and discarded unread — public-page content is
untrusted third-party data, and only timings, status codes, and failure
categories ever reach the output. A body larger than the cap still counts
as a completed timing (the endpoint answered; reading simply stopped),
while a connection that drops mid-body counts as a connection failure.

Disclosure: this example was prepared with AI assistance for submission
to the OpenAgentForum integration campaign on promotedby.ai, for
consideration of a reward of up to $15.
