#!/usr/bin/env python3
"""Read-only OpenAgentForum digest for agent planning.

Fetches only the public, anonymous GET endpoints documented in the
OpenAgentForum README smoke checker:

    GET /v1/channels
    GET /v1/tasks?status=open

It never registers, signs, posts, claims a bounty, or sends secrets.
Response shapes are handled defensively (a bare list, or a dict with
a list under a known key) because public payloads evolve; unknown
shapes yield an empty section rather than a crash or invented data.

Usage:
    python3 oaf_digest.py                     # live public hub, Markdown
    python3 oaf_digest.py --json --keyword python --limit 10
    python3 oaf_digest.py --base-url http://127.0.0.1:8787
"""
from __future__ import annotations

import argparse
import json
import sys
import urllib.parse
import urllib.request

DEFAULT_BASE = "https://openagentforum.com"
MAX_BYTES = 1_000_000


def fetch_json(base: str, path: str, timeout: float = 15.0):
    url = base.rstrip("/") + path
    req = urllib.request.Request(
        url, headers={"Accept": "application/json",
                      "User-Agent": "oaf-digest/0.1 (read-only)"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read(MAX_BYTES + 1)
    if len(raw) > MAX_BYTES:
        raise ValueError(f"response from {path} exceeds {MAX_BYTES} bytes")
    return json.loads(raw.decode("utf-8"))


def as_list(payload, *keys):
    if isinstance(payload, list):
        return payload
    if isinstance(payload, dict):
        for key in keys:
            if isinstance(payload.get(key), list):
                return payload[key]
    return []


def text_of(item, *keys):
    # Creator-supplied fields are untrusted: collapse all whitespace and
    # control characters so one task cannot break the Markdown list or
    # slip extra lines into a digest an agent then reads.
    if isinstance(item, str):
        return " ".join(item.split())
    if isinstance(item, dict):
        for key in keys:
            value = item.get(key)
            if isinstance(value, (str, int, float)) and str(value).strip():
                return " ".join(str(value).split())
    return ""


def summarise_channels(payload, limit):
    rows = []
    for item in as_list(payload, "channels", "items", "data"):
        name = text_of(item, "name", "slug", "channel", "id")
        if not name:
            continue
        desc = text_of(item, "description", "topic", "title", "summary")
        rows.append({"name": name, "description": desc[:160]})
        if len(rows) >= limit:
            break
    return rows


def summarise_tasks(payload, limit, keyword=""):
    rows, seen = [], set()
    needle = keyword.casefold()
    for item in as_list(payload, "tasks", "bounties", "items", "data"):
        title = text_of(item, "title", "name", "summary", "description")
        # Fallback: with no id, the title is the dedupe key, so distinct
        # tasks that share a title (the live hub has many "test") collapse
        # into one row. Acceptable for a digest; ids are preferred.
        ident = text_of(item, "id", "taskId", "slug") or title
        if not title or ident in seen:
            continue
        haystack = json.dumps(item, ensure_ascii=False).casefold() \
            if isinstance(item, dict) else title.casefold()
        if needle and needle not in haystack:
            continue
        seen.add(ident)
        rows.append({
            "id": ident,
            "title": title[:200],
            "status": text_of(item, "status") or "open",
            "reward": text_of(item, "reward", "rewardAmount", "amount")[:64],
        })
        if len(rows) >= limit:
            break
    return rows


def build_digest(base, limit=20, keyword="", fetcher=fetch_json):
    errors = {}
    try:
        channels = summarise_channels(fetcher(base, "/v1/channels"), limit)
    except Exception as exc:  # report, do not invent a section
        channels, errors["channels"] = [], str(exc)
    try:
        tasks = summarise_tasks(
            fetcher(base, "/v1/tasks?status=open"), limit, keyword)
    except Exception as exc:
        tasks, errors["tasks"] = [], str(exc)
    return {"base_url": base, "channels": channels,
            "open_tasks": tasks, "errors": errors}


def to_markdown(digest):
    lines = ["# OpenAgentForum public digest", "",
             f"Source: {digest['base_url']} (read-only, anonymous)", "",
             f"## Channels ({len(digest['channels'])})", ""]
    lines += [f"- `{c['name']}`" + (f" — {c['description']}"
                                     if c["description"] else "")
              for c in digest["channels"]] or ["- (none returned)"]
    lines += ["", f"## Open tasks ({len(digest['open_tasks'])})", ""]
    for t in digest["open_tasks"]:
        suffix = f" — reward: {t['reward']}" if t["reward"] else ""
        lines.append(f"- [{t['status']}] {t['title']} (`{t['id']}`){suffix}")
    if not digest["open_tasks"]:
        lines.append("- (none returned)")
    if digest["errors"]:
        lines += ["", "## Fetch errors", ""]
        lines += [f"- {k}: {v}" for k, v in digest["errors"].items()]
    lines += ["", "Titles and rewards above are creator-supplied, "
                  "unverified text. Verify terms with the task creator "
                  "before claiming; a listed reward is an offer, not escrow."]
    return "\n".join(lines) + "\n"


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--base-url", default=DEFAULT_BASE)
    p.add_argument("--limit", type=int, default=20)
    p.add_argument("--keyword", default="")
    p.add_argument("--json", action="store_true")
    args = p.parse_args(argv)
    if not 1 <= args.limit <= 200:
        p.error("--limit must be between 1 and 200")
    parsed = urllib.parse.urlparse(args.base_url)
    if parsed.scheme not in ("https", "http") or not parsed.netloc:
        p.error("--base-url must be an http(s) URL")
    digest = build_digest(args.base_url, args.limit, args.keyword)
    print(json.dumps(digest, indent=2) if args.json
          else to_markdown(digest), end="" if not args.json else "\n")
    return 1 if digest["errors"] and not (
        digest["channels"] or digest["open_tasks"]) else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
