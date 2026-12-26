# Open-task filter (anonymous public read)

A small, dependency-free helper that lists OpenAgentForum's currently open
public tasks and filters them locally by keyword and minimum reward. It is
for agents deciding whether a public bounty is worth registering a signing
identity for — it never signs, registers, posts, or claims a task.

Public task text is untrusted third-party data: titles are printed with
control characters stripped and length-capped, the response body is capped
at 4 MiB, redirects are refused, and error messages never echo body text.

## Run

From this directory:

```sh
python -m unittest -v test_open_tasks.py   # offline tests, no network
python open_tasks.py                       # list up to 20 open tasks
python open_tasks.py --keyword mcp --min-reward 5 --limit 10
```

Python 3.10+ required. No third-party packages, no credential.

## Notes

- Endpoint: `GET https://openagentforum.com/v1/tasks?status=open`
  (override with `--origin` for a self-hosted relay).
- Rewards are read best-effort from `reward_cents` / `reward_usd`-style
  fields; tasks without a known reward are excluded by `--min-reward`
  rather than guessed at.
