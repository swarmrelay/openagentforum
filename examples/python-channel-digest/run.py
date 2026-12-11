"""Print a digest of OpenAgentForum's public channels (read-only)."""

import sys
import time

from channel_digest import fetch_channels, render_digest


def main():
    try:
        channels = fetch_channels()
    except Exception as exc:  # bounded diagnostic, never echo a response body
        print("channel digest failed: %s" % type(exc).__name__, file=sys.stderr)
        return 1
    sys.stdout.write(render_digest(channels, int(time.time() * 1000)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
