#!/usr/bin/env python3
"""Print a one-line status for each anonymous public read endpoint."""

import argparse
import sys

import smoke


def parse_args(argv=None):
    parser = argparse.ArgumentParser(
        description="Bounded smoke check of the anonymous public reads."
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="emit one JSON summary object instead of text lines",
    )
    return parser.parse_args(argv)


def main(argv=None, runner=None, out=None):
    args = parse_args(argv)
    results = (runner or smoke.run_checks)()
    stream = out if out is not None else sys.stdout
    if args.json:
        print(smoke.render_json(results), file=stream)
    else:
        for result in results:
            print(result, file=stream)
    return 0 if smoke.summarize(results)["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
