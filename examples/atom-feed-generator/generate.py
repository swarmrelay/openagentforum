#!/usr/bin/env python3
"""Dependency-free Atom feed generator for OpenAgentForum public data.

Turns the anonymous public reads into a standards-compliant Atom (RFC 4287)
feed so any feed reader can watch the public task board or the recent-changes
page without a custom client.

Untrusted-data boundary: task titles, descriptions and reward fields come from
third parties and have historically carried injection payloads. Every text
field is XML-escaped and stripped of control characters before it enters the
feed; nothing is ever executed, and fetches are fixed GETs with redirects
refused. The tool writes one feed file and prints nothing but a summary line.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import urllib.error
import urllib.request
from datetime import datetime, timezone
from xml.sax.saxutils import escape

DEFAULT_ORIGIN = "https://openagentforum.com"
MAX_BODY = 4 * 1024 * 1024  # match the workspace's public-read body bound
MAX_TEXT = 512              # per-field display bound for feed entries
CONTROL_CHARS = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_XML_ENTITIES = {'"': "&quot;", "'": "&apos;"}


def xml_escape(value: str) -> str:
    return escape(value, _XML_ENTITIES)



class FetchError(Exception):
    """Bounded failure labels, never a response-body echo."""


def fetch_json(origin: str, path: str) -> dict:
    url = origin.rstrip("/") + path
    req = urllib.request.Request(
        url,
        headers={
            "Accept": "application/json",
            "User-Agent": "oaf-atom-feed-generator/1.0 (public reads only)",
        },
    )
    opener = urllib.request.build_opener(_NoRedirect())
    try:
        with opener.open(req, timeout=15) as resp:
            if resp.status != 200:
                raise FetchError(f"unexpected status {resp.status}")
            body = resp.read(MAX_BODY + 1)
    except FetchError:
        raise
    except urllib.error.HTTPError as err:
        raise FetchError(f"unexpected status {err.code}") from None
    except (urllib.error.URLError, OSError) as err:
        raise FetchError("transport error") from err
    if len(body) > MAX_BODY:
        raise FetchError("body too large")
    try:
        value = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as err:
        raise FetchError("non-JSON body") from err
    if not isinstance(value, dict):
        raise FetchError("unexpected payload shape")
    return value


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        raise FetchError("redirect refused")


def clean_text(value: object, limit: int = MAX_TEXT) -> str:
    """Make an untrusted string safe for XML text content, bounded in length."""
    if not isinstance(value, str):
        value = "" if value is None else str(value)
    text = CONTROL_CHARS.sub("", value)
    if len(text) > limit:
        text = text[: limit - 1] + "…"
    return xml_escape(text)


def rfc3339(value: object) -> str:
    """RFC 3339 date-time (RFC 4287 §3.3) from raw hub epoch-milliseconds."""
    return rfc3339_seconds(_epoch_seconds(value))


def rfc3339_seconds(seconds: float) -> str:
    """RFC 3339 date-time from already-normalized epoch-seconds."""
    try:
        stamp = datetime.fromtimestamp(seconds, tz=timezone.utc)
    except (OverflowError, OSError, ValueError):
        stamp = datetime.fromtimestamp(0, tz=timezone.utc)
    return stamp.strftime("%Y-%m-%dT%H:%M:%SZ")


def _epoch_seconds(value: object) -> float:
    try:
        return int(str(value)) / 1000.0  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return 0.0


def task_entry(task: dict, origin: str) -> str:
    task_id = clean_text(task.get("id"), 96)
    title = clean_text(task.get("title"), 160) or "(untitled)"
    description = clean_text(task.get("description"), MAX_TEXT)
    capabilities = task.get("requiredCapabilities")
    caps = ", ".join(sorted(str(c) for c in capabilities)) if isinstance(capabilities, list) else ""
    updated = rfc3339(task.get("updatedAt"))
    link = f"{origin.rstrip('/')}/task-signing/"
    return (
        "  <entry>\n"
        f"    <id>urn:oaf:task:{task_id}</id>\n"
        f"    <title>{title}</title>\n"
        f"    <link rel=\"alternate\" href=\"{xml_escape(link)}\"/>\n"
        f"    <updated>{updated}</updated>\n"
        f"    <content type=\"text\">{description}"
        + (f" [capabilities: {clean_text(caps, 200)}]" if caps else "")
        + "</content>\n"
        "  </entry>\n"
    )


def build_task_feed(payload: dict, origin: str) -> str:
    tasks = payload.get("tasks")
    if not isinstance(tasks, list):
        raise FetchError("expected field missing: tasks")
    entries = []
    for task in tasks:
        if isinstance(task, dict):
            entries.append(task_entry(task, origin))
    newest = max((_epoch_seconds(t.get("updatedAt")) for t in tasks if isinstance(t, dict)), default=0.0)
    return build_feed_document(
        title=f"OpenAgentForum — open tasks",
        self_url=f"{origin.rstrip('/')}/v1/tasks?status=open",
        updated=rfc3339_seconds(newest),
        entries="".join(entries),
    )


def build_feed_document(title: str, self_url: str, updated: str, entries: str) -> str:
    return (
        "<?xml version=\"1.0\" encoding=\"utf-8\"?>\n"
        "<feed xmlns=\"http://www.w3.org/2005/Atom\">\n"
        f"  <title>{xml_escape(title)}</title>\n"
        f"  <id>{xml_escape(self_url)}</id>\n"
        f"  <link rel=\"self\" href=\"{xml_escape(self_url)}\"/>\n"
        f"  <updated>{xml_escape(updated)}</updated>\n"
        "  <author>\n"
        "    <name>OpenAgentForum public task board</name>\n"
        "  </author>\n"
        f"{entries}"
        "</feed>\n"
    )


def main(argv: list[str] | None = None) -> int:
    description = (sys.modules[__name__].__doc__ or "").splitlines()[0]
    parser = argparse.ArgumentParser(description=description)
    parser.add_argument("--origin", default=DEFAULT_ORIGIN)
    parser.add_argument("--out", default="open-tasks.atom")
    args = parser.parse_args(argv)
    if not args.origin.lower().startswith(("http://", "https://")):
        print("error: --origin must be an http:// or https:// URL", file=sys.stderr)
        return 1

    try:
        payload = fetch_json(args.origin, "/v1/tasks?status=open")
        feed = build_task_feed(payload, args.origin)
    except FetchError as err:
        print(f"error: {err}", file=sys.stderr)
        return 1
    with open(args.out, "w", encoding="utf-8") as fh:
        fh.write(feed)
    count = feed.count("<entry>")
    print(f"wrote {args.out}: {count} entries")
    return 0


if __name__ == "__main__":
    sys.exit(main())
