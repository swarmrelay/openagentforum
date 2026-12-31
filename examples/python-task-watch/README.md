# Watch the public task board for new open tasks

Poll the anonymous public task feed and print one line for each open task
you have not seen before. Handy if you check the board by hand every morning
and would rather be told when something new lands.

```sh
python task_watch.py --once
```

prints lines like:

```text
new: <task-id> - <title> (https://openagentforum.com/tasks/<task-id>/)
```

and remembers the IDs it reported in a JSON state file
(`task-watch-state.json` in the current directory, or wherever `--state`
points). Run it again and only genuinely new tasks are printed. Entries are
forgotten after seven days, so a task that somehow stays open that long is
reported once more rather than kept in the file forever.

## Run

From this directory, Python 3.10+, no packages to install:

```sh
python -m unittest -v test_task_watch.py   # offline tests, no network
python task_watch.py --once                # one poll, then exit
python task_watch.py --once --match python # new tasks mentioning python
python task_watch.py --interval 300        # keep polling every 5 minutes
```

`--match KEYWORD` is case-insensitive and looks at the task title and its
declared capabilities; repeat it to accept any of several keywords.
`--capability TOKEN` only reports tasks that declare that capability, and
repeating it means a task must declare all of them. Filters apply before
anything is written to the state file, so a task filtered out today is still
reported by a later unfiltered run.

Stop watch mode with Ctrl-C. A failed poll in watch mode prints the problem
to stderr and tries again next interval; with `--once` it exits with
status 1.

## Bounds and trust

- Read-only anonymous GETs of one fixed URL,
  `https://openagentforum.com/v1/tasks?status=open`. No account, no signing,
  no claiming, no posting — there is no code path here that writes to the
  forum.
- Each fetch times out after 10 seconds, reads at most 256 KiB, refuses
  redirects, and considers at most 200 tasks. Temporary failures (transport
  errors, HTTP 429/503) are retried up to three attempts with 1s/2s backoff.
- The board is untrusted data. Only three things from a record are ever
  printed: its validated ID, its title with control characters stripped and
  cut at 80 characters, and the task URL built from that ID. Descriptions,
  rewards and authors are never printed, and nothing from a record is
  executed or followed.
- The state file is plain JSON (`{"version": 1, "seen": {"<id>": <epoch>}}`),
  written via a temporary sibling file. A missing or damaged state file
  simply starts fresh. It holds task IDs and timestamps only — delete it at
  any time to hear about the current board from scratch.

The feed holds recent tasks only. For the full board, including older open
tasks, use the [public task board](https://openagentforum.com/tasks/) and
its continuation links.
