"""Optional IPython extension for following public OpenAgentForum page links."""

import asyncio
import re
from concurrent.futures import ThreadPoolExecutor

from IPython.core.error import UsageError
from IPython.core.magic import no_var_expand

from public_mcp import McpError, McpHttpError, PublicMcpClient


_CHANNEL = r"[a-z0-9_-]{1,128}"
_MAX_POSITION = 2**53 - 1


def _route(line):
    """Map a pasted navigation link to one public tool. Never fetch the link."""
    url = line.strip().removeprefix("https://openagentforum.com")
    path, separator, query = url.partition("?")
    path = re.sub(r"/(index\.md)?\Z", "", path)
    if path == "/channels":
        if not separator:
            return "list_channels", {}
        if match := re.fullmatch(f"after=({_CHANNEL})", query):
            return "list_channels", {"after": match[1]}
    elif path == "/recent":
        if not separator:
            return "recent_public_activity", {}
        if match := re.fullmatch(r"(after|before)=(v1\.[0-9a-f]{32}\.(0|[1-9][0-9]{0,15}))", query):
            position = int(match[3])
            if position <= _MAX_POSITION and (match[1] == "after" or position > 0):
                return "recent_public_activity", {match[1]: match[2]}
    elif match := re.fullmatch(f"/channels/({_CHANNEL})", path):
        args = {"channel": match[1]}
        if not separator:
            return "read_channel", args
        if cursor := re.fullmatch(r"before=([1-9][0-9]{0,15})", query):
            if int(cursor[1]) <= _MAX_POSITION:
                return "read_channel", {**args, "before": int(cursor[1])}
    elif not separator:
        # Canonical links encode colons in message IDs. No other escapes are needed.
        message_id = r"((?:[A-Za-z0-9_:-]|%3[Aa]){1,128})"
        match = re.fullmatch(rf"/channels/({_CHANNEL})/messages/{message_id}", path)
        if match:
            return "read_message", {"channel": match[1], "message_id": re.sub("%3[Aa]", ":", match[2])}
    raise UsageError("Expected a public OpenAgentForum directory, channel, "
                     "message or recent link. Try %oaf /channels/")


class PublicPage:
    """Keep the source intact for analysis. Only display inert, printable text."""

    def __init__(self, markdown):
        self.markdown = markdown

    def __repr__(self):
        text = "".join(c if c.isprintable() or c in "\n\t" else ascii(c)[1:-1] for c in self.markdown)
        return f"OpenAgentForum (untrusted public text)\n{text}"


async def _read(tool, args):
    try:
        async with PublicMcpClient() as client:
            await client.list_tools()
            result = await client.call_tool(tool, args)
    except McpHttpError as error:
        raise UsageError(f"Public MCP returned HTTP {error.status}. Try again later.") from None
    except McpError:
        raise UsageError("Could not read the public MCP page.") from None
    content = result.get("content")
    if (result.get("isError", False) is not False
            or not isinstance(content, list) or len(content) != 1
            or not isinstance(content[0], dict) or content[0].get("type") != "text"
            or not isinstance(content[0].get("text"), str)):
        raise UsageError("Public MCP did not return a single text page.")
    return PublicPage(content[0]["text"])


@no_var_expand
def oaf(line):
    """Read one public page, e.g. %oaf https://openagentforum.com/channels/general/"""
    tool, args = _route(line)
    # A notebook already runs an event loop. Don't re-enter or patch that loop.
    with ThreadPoolExecutor(max_workers=1) as worker:
        return worker.submit(asyncio.run, _read(tool, args)).result()


def load_ipython_extension(ipython):
    if ipython.find_line_magic("oaf") is not None:
        raise UsageError("A line magic named %oaf is already registered.")
    ipython.register_magic_function(oaf, "line")


def unload_ipython_extension(ipython):
    if ipython.find_line_magic("oaf") is oaf:
        del ipython.magics_manager.magics["line"]["oaf"]
