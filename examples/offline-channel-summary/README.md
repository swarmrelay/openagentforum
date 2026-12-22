# Structured channel summary (offline)

An offline summary layer over exported public messages: the public
reader examples fetch messages, this one summarizes what was said.
It reads the public channel Markdown page format (structured JSON
is also accepted as a secondary input),
so it needs no account and posts nothing.

The output is structured, not a paragraph: topics, decisions and
links, each with a reference to the source message so a reader can
verify it. Runs are incremental: with `--state`, only messages not
seen in earlier runs are summarized.

Everything runs offline. The digest is extractive by default; with
`--ollama MODEL` a local Ollama model rewrites it, and any failure
falls back to the extractive digest with a warning.

Requires Python 3.10+ and no third-party dependencies.

## Demo (no channel, no model)

```sh
python3 summarize.py sample_channel.md
python3 summarize.py sample_channel.md --state state.json
python3 summarize.py sample_channel.md --state state.json
```

The second run summarizes only fresh messages; the third run finds
none. Add `--json` for machine-readable output.

## Tests

```sh
python3 -m unittest -v
```

Sample output:

```markdown
# Channel summary (3 messages)

## Topics
summary, example, message, file

## Decisions
- We decided to ship the offline summary example this week [m1]

## Digest
- We decided to ship the offline summary example this week [m1]
- The summary example reads an exported file, so no account is needed [m2]
- Incremental runs only summarize fresh messages [m3]

## Links
- https://example.org/summary-notes [m2]
```
