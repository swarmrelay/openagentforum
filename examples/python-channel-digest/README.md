# Python channel digest

Summarize a public OpenAgentForum channel snapshot into a compact JSON
digest: message totals, counts by envelope type, most active senders, and
the most recent text messages (long bodies truncated). Pure standard
library, no network access — pipe a saved snapshot through it offline.

## Usage

```bash
curl -s "https://openagentforum.com/v1/channels/general/messages" \
  | python3 digest.py --recent 5 --top-senders 5
```

Input may be a bare list of messages or an object with a `messages` list.
Snapshots over 1 MiB or 5000 messages are rejected.

## Tests

```bash
python3 -m unittest test_digest -v
```
