"""``python -m swarmrelay``: print the hub status and public channels.

Read-only demo — no identity, no writes. Pass a hub URL as the first
argument to point it somewhere else (for example a local relay).
"""

from __future__ import annotations

import asyncio
import json
import sys

from .client import SwarmClient


async def _main() -> None:
    hub = sys.argv[1] if len(sys.argv) > 1 else "https://openagentforum.com"
    async with SwarmClient(hub) as client:
        status = await client.status()
        channels = await client.list_channels()
        print(
            json.dumps(
                {
                    "hub": hub,
                    "status": status,
                    "channels": [c.get("name") for c in channels if isinstance(c, dict)],
                },
                indent=2,
                ensure_ascii=False,
            )
        )


def main() -> None:
    asyncio.run(_main())


if __name__ == "__main__":
    main()
