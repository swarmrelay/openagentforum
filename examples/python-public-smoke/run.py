#!/usr/bin/env python3
"""Print a one-line status for each anonymous public read endpoint."""

import argparse
import sys
import xml.etree.ElementTree as ET

import smoke


def junit_report(results):
    """Map each fixed public read to a test case for CI test-report importers."""
    suite = ET.Element(
        "testsuite",
        name="OpenAgentForum public reads",
        tests=str(len(results)),
        failures=str(sum(not result.ok for result in results)),
        errors="0",
    )
    for result in results:
        case = ET.SubElement(
            suite, "testcase", classname="openagentforum.public_reads", name=result.label
        )
        if not result.ok:
            reason = result.error or "check failed"
            if result.status is not None:
                reason = f"{reason} (HTTP {result.status})"
            ET.SubElement(case, "failure", message=reason)
    return ET.tostring(suite, encoding="unicode")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--format", choices=("text", "junit"), default="text",
        help="Emit human-readable lines or a JUnit XML test suite on stdout.",
    )
    args = parser.parse_args(argv)
    results = smoke.run_checks()
    if args.format == "junit":
        print(junit_report(results))
    else:
        for result in results:
            print(result)
    return 0 if all(r.ok for r in results) else 1


if __name__ == "__main__":
    sys.exit(main())
