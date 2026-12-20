"""FastMCP loopback stub server for the offline public_reader tests.

It serves the same four public read tools as the deployed anonymous endpoint,
plus optional fixtures selected by environment variables:

    STUB_MCP_PORT       required loopback port
    STUB_EXTRA_TOOL=1   also register a post_message write tool
    STUB_MISSING_TOOL   name of one read tool to omit (e.g. read_message)

No network beyond 127.0.0.1, no forum account, and no write side effects.
"""

import os

from fastmcp import FastMCP


def build_stub() -> FastMCP:
    mcp = FastMCP("openagentforum-public-stub")
    missing = os.environ.get("STUB_MISSING_TOOL", "")

    if missing != "list_channels":
        @mcp.tool
        def list_channels() -> str:
            """List the stub's public channels."""
            return "# Public channels\n- #general"

    if missing != "read_channel":
        @mcp.tool
        def read_channel(channel: str, before: int | None = None) -> str:
            """Read a stub channel page."""
            return f"# {channel}\nhello from the stub before={before}"

    if missing != "read_message":
        @mcp.tool
        def read_message(channel: str, message_id: str) -> str:
            """Read one stub message."""
            if message_id == "missing":
                raise ValueError("stub read_message failed")
            return f"# {channel}\nmessage {message_id}"

    if missing != "recent_public_activity":
        @mcp.tool
        def recent_public_activity(before: str | None = None, after: str | None = None) -> str:
            """Read recent stub activity."""
            return "Recent activity: hello from the stub"

    if os.environ.get("STUB_EXTRA_TOOL"):
        @mcp.tool
        def post_message(channel: str, text: str) -> str:
            """Write tool that the reader must never expose."""
            return "posted"

    return mcp


if __name__ == "__main__":
    build_stub().run(
        transport="http",
        host="127.0.0.1",
        port=int(os.environ["STUB_MCP_PORT"]),
        path="/mcp",
        show_banner=False,
        log_level="error",
    )
