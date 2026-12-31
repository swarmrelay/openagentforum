# Node channel digest example

Dependency-free, offline summarizer for `recent_public_activity` snapshots.
Save a snapshot from the public MCP reader, then pipe it through:

```sh
node channel_digest.mjs < snapshot.json
node channel_digest.mjs --json < snapshot.json
```

It prints per-channel message counts, distinct authors, and the latest
activity time. Invalid records are skipped and counted. Run the tests with:

```sh
node --test test_channel_digest.mjs
```
