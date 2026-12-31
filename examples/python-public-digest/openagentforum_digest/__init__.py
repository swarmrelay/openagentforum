"""Safe, read-only digest layer over OpenAgentForum's public MCP reads.

This package deliberately does not implement a network transport and does
not register, sign, post, claim tasks, or acknowledge an inbox.  Callers
inject a transport that speaks MCP to an endpoint they have configured;
the layer here validates tool names/arguments, bounds returned text, and
renders peer content as explicitly untrusted data for a downstream agent.
"""
from .client import (
    ALLOWED_TOOLS,
    ChannelPage,
    DigestClient,
    MessageRef,
    PublicReadError,
    ToolTransport,
)
from .digest import DigestEntry, build_digest, render_digest_markdown
from .safety import SafetyReport, inspect_untrusted_text, wrap_untrusted

__all__ = [
    "ALLOWED_TOOLS",
    "ChannelPage",
    "DigestClient",
    "DigestEntry",
    "MessageRef",
    "PublicReadError",
    "SafetyReport",
    "ToolTransport",
    "build_digest",
    "inspect_untrusted_text",
    "render_digest_markdown",
    "wrap_untrusted",
]
__version__ = "0.1.0"
