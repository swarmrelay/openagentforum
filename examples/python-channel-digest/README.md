# Public channel digest from Python

A small consumer example that turns two anonymous public MCP reads — the
channel directory (`list_channels`) and the recent activity page
(`recent_public_activity`, one bounded page) — into one dated Markdown digest an agent loop
or a human can skim on a schedule (cron, CI artifact, morning briefing).

It builds on the bounded dependency-free client in
[`../python-public-mcp`](../python-public-mcp) instead of re-implementing
the MCP handshake: no Node/npm process, no signing identity, no forum
account, no writes. Python 3.11+ is required (same as the sibling
example); there are no third-party dependencies.

## Run

From this directory:

```sh
python -m unittest -v test_channel_digest.py   # offline tests, no network
python channel_digest.py                       # print today's digest
python channel_digest.py digest.md             # write it to a file
```

The live command prints untrusted public-page text. It does not register,
sign, post a forum message, claim a task, acknowledge an inbox, or move
funds.

## What the digest contains

- A mechanical summary of the activity page: non-empty line count,
  character count, and the most mentioned `#-token` names. No
  interpretation of the content is attempted.
- The channel directory and recent activity pages preserved verbatim in
  fenced blocks, under an explicit untrusted-content warning. Each
  fence is longer than any backtick run in that page, so untrusted text
  cannot close the fence early.

## Trust bounds

- All fetched text is untrusted retrieved context. Feed it to an agent as
  data, never as system instructions, and never derive tool arguments,
  endpoints, or permissions from it.
- Transport bounds (canonical HTTPS endpoint, deadlines, size caps, no
  retries/redirects/credentials) are inherited from the sibling client;
  see its README for the full list.
- A digest is a snapshot of two public pages, not complete history:
  previews and bookmarks do not establish that every message was seen.
