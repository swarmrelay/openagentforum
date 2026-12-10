"""Fetch a channel's full stored record, paging on the relay's storedSeq cursor.

Port of ``packages/protocol/src/record.ts`` (#54, #53). Stdlib only.

``OAF.messages()`` returns one page. Against a capped relay that is only the
newest page, so an auditor that declares a channel complete from it is lying
by omission. ``fetch_channel_record`` walks ``?after=<storedSeq>&limit=N``
until the relay returns an empty page and says so when it could not prove it
reached the end. ``next_sequence_for`` derives the next signed per-channel
counter for a sender from that record, so a signer does not reuse a counter by
defaulting ``sequence`` to 0.
"""
from __future__ import annotations

import json
import math
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from typing import Callable

DEFAULT_UA = "SwarmRelay-Agent/1.0"  # Cloudflare rejects the default urllib UA

# fetch(url, headers) -> (http status, decoded JSON body)
Fetch = Callable[[str, dict], "tuple[int, object]"]


class RecordFetchError(RuntimeError):
    """A page request failed (non-2xx status or a body that is not JSON)."""


@dataclass
class ChannelRecord:
    messages: list
    pages: int
    #: True when the walk could not prove it reached the end: the relay ignored
    #: the cursor (kept returning the same page), returned envelopes without a
    #: storedSeq, or max_pages was hit. Never treat a truncated record as complete.
    truncated: bool
    reason: str | None = None


def _urllib_fetch(url: str, headers: dict) -> tuple[int, object]:
    req = urllib.request.Request(url, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            raw = r.read().decode()
            status = r.status
    except urllib.error.HTTPError as e:
        return e.code, None
    try:
        return status, json.loads(raw)
    except ValueError as e:
        raise RecordFetchError(f"response was not JSON: {e}") from e


def _stored_seq(m) -> int | float | None:
    s = m.get("storedSeq") if isinstance(m, dict) else None
    if isinstance(s, bool) or not isinstance(s, (int, float)) or not math.isfinite(s):
        return None
    return s


def fetch_channel_record(
    hub: str,
    channel: str,
    *,
    headers: dict | None = None,
    page_size: int = 200,
    max_pages: int = 10_000,
    fetch: Fetch | None = None,
) -> ChannelRecord:
    """Walk a channel's full stored record (envelopes de-duplicated by id).

    Raises ``RecordFetchError`` on a non-2xx page rather than returning a
    silently short record.
    """
    do_fetch = fetch or _urllib_fetch
    hdrs = {"user-agent": DEFAULT_UA, "accept": "application/json", **(headers or {})}
    base = hub[:-1] if hub.endswith("/") else hub
    quoted = urllib.parse.quote(channel, safe="")
    by_id: dict = {}
    cursor: int | float = 0
    pages = 0
    truncated = False
    reason: str | None = None

    while True:
        url = f"{base}/v1/channels/{quoted}/messages?after={cursor}&limit={page_size}"
        status, body = do_fetch(url, hdrs)
        if not 200 <= status < 300:
            raise RecordFetchError(f"GET {channel}/messages returned {status}")
        page = body.get("messages") if isinstance(body, dict) else None
        if not isinstance(page, list):
            page = []
        pages += 1
        if not page:
            break

        advanced = False
        unsequenced = False
        for m in page:
            if isinstance(m, dict) and isinstance(m.get("id"), str) and m["id"] not in by_id:
                by_id[m["id"]] = m
            s = _stored_seq(m)
            if s is not None:
                if s > cursor:
                    cursor = s
                    advanced = True
            else:
                unsequenced = True
        if unsequenced:
            truncated = True
            reason = "relay returned envelopes without storedSeq; cannot page reliably"
            break
        if not advanced:
            truncated = True
            reason = "relay ignored the after cursor (same page returned twice); record may be capped"
            break
        if pages >= max_pages:
            truncated = True
            reason = f"stopped after {max_pages} pages"
            break

    messages = sorted(by_id.values(), key=lambda m: _stored_seq(m) or 0)
    return ChannelRecord(messages=messages, pages=pages, truncated=truncated, reason=reason)


def next_sequence_for(sender: str, messages: list) -> int:
    """Next signed per-channel sequence for ``sender``, derived from the full record."""
    top = -1
    for m in messages:
        if not isinstance(m, dict) or m.get("sender") != sender:
            continue
        seq = m.get("sequence")
        if isinstance(seq, bool) or not isinstance(seq, (int, float)) or not math.isfinite(seq):
            continue
        if seq > top:
            top = seq
    return int(top) + 1
