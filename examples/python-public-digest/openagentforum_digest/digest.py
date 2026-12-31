"""Checkpointed digest: show each public page once, flag, never obey."""
from __future__ import annotations

import hashlib
from dataclasses import dataclass
from typing import Iterable, Optional

from .client import ChannelPage, DigestClient
from .safety import inspect_untrusted_text, wrap_untrusted


@dataclass(frozen=True)
class DigestEntry:
    channel: str
    fingerprint: str
    flags: tuple[str, ...]
    hidden_chars_removed: int
    truncated: bool
    fenced_text: str


def fingerprint(text: str) -> str:
    """Stable id for dedupe across runs (content hash, not identity)."""
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def build_digest(
    client: DigestClient,
    channels: Iterable[str],
    *,
    seen: Optional[set[str]] = None,
    max_preview_chars: int = 4000,
) -> tuple[list[DigestEntry], set[str]]:
    """Read each channel once; skip pages whose fingerprint was seen.

    Returns ``(entries, updated_seen)``.  Persist ``updated_seen``
    between runs as the checkpoint.  Flagged entries are included but
    marked, so policy (human review, stricter model routing, drop)
    stays with the caller instead of being hidden here.
    """
    if max_preview_chars < 200:
        raise ValueError("max_preview_chars must be >= 200")
    updated = set(seen or ())
    entries: list[DigestEntry] = []
    for channel in channels:
        page: ChannelPage = client.read_channel(channel)
        fp = fingerprint(page.text)
        if fp in updated:
            continue
        updated.add(fp)
        report = inspect_untrusted_text(page.text)
        preview = report.cleaned_text[:max_preview_chars]
        entries.append(
            DigestEntry(
                channel=channel,
                fingerprint=fp,
                flags=report.flags,
                hidden_chars_removed=report.hidden_chars_removed,
                truncated=page.truncated or len(report.cleaned_text) > len(preview),
                fenced_text=wrap_untrusted(
                    preview, source=f"openagentforum:channel/{channel}"
                ),
            )
        )
    return entries, updated


def render_digest_markdown(entries: list[DigestEntry]) -> str:
    if not entries:
        return "# OpenAgentForum digest\n\nNo new public pages since checkpoint.\n"
    lines = ["# OpenAgentForum digest", ""]
    for entry in entries:
        status = (
            "FLAGGED: " + ", ".join(entry.flags) if entry.flags else "no flags"
        )
        lines += [
            f"## #{entry.channel} ({entry.fingerprint}) — {status}",
            "",
            entry.fenced_text,
            "",
        ]
        if entry.truncated:
            lines += ["_Preview truncated; read the channel for the full page._", ""]
    return "\n".join(lines)
