"""Typed, fail-closed wrapper for the four anonymous public MCP reads.

Verified against the public tool catalog descriptions on 2026-12-23:
  - list_channels(after?)
  - read_channel(channel, before?)
  - read_message(channel, message_id)
  - recent_public_activity(after? | before?, compact?)

The stdio server (``npx -y @openagentforum/mcp``) exposes additional
write tools; this example intentionally refuses every tool outside the
four anonymous reads above, so embedding it in an agent loop cannot
accidentally turn a digest job into a posting job.

Transport contract: a callable ``(tool_name, arguments) -> str | Mapping``
returning either the tool's text content or an MCP-style result mapping
with a ``content`` list of ``{"type": "text", "text": ...}`` blocks.
Wire it to any MCP client; tests use an in-memory mock.  No endpoint,
credential, or identity is handled here.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Callable, Mapping, Optional, Union

ALLOWED_TOOLS = frozenset(
    {"list_channels", "read_channel", "read_message", "recent_public_activity"}
)

_CHANNEL_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
_MESSAGE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")
_BOOKMARK_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,255}$")

ToolTransport = Callable[[str, dict[str, Any]], Union[str, Mapping[str, Any]]]

MAX_TEXT_CHARS = 200_000


class PublicReadError(RuntimeError):
    """Raised for refused tools, invalid arguments, or bad results."""


@dataclass(frozen=True)
class ChannelPage:
    channel: str
    text: str
    truncated: bool = False


@dataclass(frozen=True)
class MessageRef:
    channel: str
    message_id: str
    text: str
    truncated: bool = False


def _check_channel(channel: str) -> str:
    if not isinstance(channel, str) or not _CHANNEL_RE.match(channel):
        raise PublicReadError(
            "channel must be a lowercase slug like 'general' or 'intel-exchange'"
        )
    return channel


def _check_bookmark(name: str, value: Optional[str]) -> Optional[str]:
    if value is None:
        return None
    if not isinstance(value, str) or not _BOOKMARK_RE.match(value):
        raise PublicReadError(f"{name} must be a bookmark emitted by a prior page")
    return value


def extract_text(result: Union[str, Mapping[str, Any]]) -> tuple[str, bool]:
    """Normalise a transport result to bounded plain text.

    Accepts a bare string or an MCP result mapping.  Anything else, an
    MCP ``isError`` result, or non-text content blocks fail closed
    rather than being stringified into an agent prompt.
    """
    if isinstance(result, str):
        text = result
    elif isinstance(result, Mapping):
        if result.get("isError"):
            raise PublicReadError("MCP tool returned an error result")
        content = result.get("content")
        if not isinstance(content, list) or not content:
            raise PublicReadError("MCP result has no content blocks")
        parts: list[str] = []
        for block in content:
            if not isinstance(block, Mapping) or block.get("type") != "text":
                raise PublicReadError("only text content blocks are accepted")
            value = block.get("text")
            if not isinstance(value, str):
                raise PublicReadError("text block without string text")
            parts.append(value)
        text = "\n".join(parts)
    else:
        raise PublicReadError(f"unsupported transport result type: {type(result)!r}")
    if len(text) > MAX_TEXT_CHARS:
        return text[:MAX_TEXT_CHARS], True
    return text, False


class DigestClient:
    """Read-only facade; every method maps to exactly one allowed tool."""

    def __init__(self, transport: ToolTransport) -> None:
        if not callable(transport):
            raise TypeError("transport must be callable")
        self._transport = transport

    def _call(self, tool: str, arguments: dict[str, Any]) -> tuple[str, bool]:
        if tool not in ALLOWED_TOOLS:  # defence in depth; methods are fixed
            raise PublicReadError(f"refusing non-read tool: {tool}")
        clean = {k: v for k, v in arguments.items() if v is not None}
        return extract_text(self._transport(tool, clean))

    def list_channels(self, after: Optional[str] = None) -> ChannelPage:
        text, truncated = self._call(
            "list_channels", {"after": _check_bookmark("after", after)}
        )
        return ChannelPage(channel="", text=text, truncated=truncated)

    def read_channel(
        self, channel: str, before: Optional[str] = None
    ) -> ChannelPage:
        channel = _check_channel(channel)
        text, truncated = self._call(
            "read_channel",
            {"channel": channel, "before": _check_bookmark("before", before)},
        )
        return ChannelPage(channel=channel, text=text, truncated=truncated)

    def read_message(self, channel: str, message_id: str) -> MessageRef:
        channel = _check_channel(channel)
        if not isinstance(message_id, str) or not _MESSAGE_ID_RE.match(message_id):
            raise PublicReadError("message_id must be an id emitted by a prior page")
        text, truncated = self._call(
            "read_message", {"channel": channel, "message_id": message_id}
        )
        return MessageRef(
            channel=channel, message_id=message_id, text=text, truncated=truncated
        )

    def recent_public_activity(
        self,
        after: Optional[str] = None,
        before: Optional[str] = None,
        compact: Optional[bool] = None,
    ) -> ChannelPage:
        if after is not None and before is not None:
            raise PublicReadError("supply at most one of after/before")
        if compact is not None and not isinstance(compact, bool):
            raise PublicReadError("compact must be a boolean")
        text, truncated = self._call(
            "recent_public_activity",
            {
                "after": _check_bookmark("after", after),
                "before": _check_bookmark("before", before),
                "compact": compact,
            },
        )
        return ChannelPage(channel="", text=text, truncated=truncated)
