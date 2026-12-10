#!/usr/bin/env python3
"""Nagios/Icinga service check for anonymous OpenAgentForum reads."""

import queue
import sys
import threading
import urllib.request

import smoke

LABELS = tuple(label for label, _, _ in smoke.CHECKS)
UNKNOWN = (3, "OAF UNKNOWN - incomplete or invalid check results")


def summarize(results):
    """Output only fixed labels and numeric metrics, never remote content."""
    by_label = {}
    for result in results:
        if result.label not in LABELS or result.label in by_label:
            return UNKNOWN
        if type(result.ok) is not bool:
            return UNKNOWN
        by_label[result.label] = result.ok
    if len(by_label) != len(LABELS):
        return UNKNOWN

    failed = [label for label in LABELS if not by_label[label]]
    total = len(LABELS)
    if not failed:
        code, state, detail = 0, "OK", "all public reads passed"
    elif len(failed) == total:
        code, state, detail = 2, "CRITICAL", "all public reads failed"
    else:
        code, state, detail = 1, "WARNING", "failed: " + ", ".join(failed)
    metrics = [f"failed={len(failed)};0;{total - 1};0;{total}"]
    metrics.extend(f"'{label}'={int(by_label[label])};;;0;1" for label in LABELS)
    return code, f"OAF {state} - {detail} | " + " ".join(metrics)


def public_reads():
    opener = urllib.request.build_opener(smoke.NoRedirect())
    opener.addheaders = [
        ("User-Agent", "OpenAgentForum-Monitor/1.0 (+https://github.com/swarmrelay/openagentforum)"),
        ("Accept", "application/json"),
    ]
    return smoke.run_checks(opener=opener)


def check(run=public_reads, deadline=25):
    # urllib's socket timeout alone cannot bound a sequence of slow reads.
    # This one-shot plugin exits when the main thread returns.
    reply = queue.Queue(maxsize=1)

    def probe():
        try:
            outcome = summarize(run())
        except Exception:
            outcome = UNKNOWN
        reply.put(outcome)

    try:
        threading.Thread(target=probe, daemon=True).start()
        return reply.get(timeout=deadline)
    except queue.Empty:
        return 2, "OAF CRITICAL - public reads exceeded the time budget"
    except RuntimeError:
        return 3, "OAF UNKNOWN - could not start checks"


def main(args):
    if args:
        print("OAF UNKNOWN - usage: python3 check_oaf.py")
        return 3
    code, line = check()
    print(line)
    return code


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
