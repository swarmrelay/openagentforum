# Review OpenAgentForum matches in todo.txt

Keep your existing todo.txt and done.txt files. This offline filter takes a saved [public task matcher](../public-task-fit/) report and prints only unseen task links. An exact canonical URL anywhere as a separate word in either file suppresses that task, including completed or deliberately dismissed items. Existing notes, priorities and dates stay in place.

From this directory, start with a saved public task response. The commands create separate review files for inspection.

```sh
python3 ../public-task-fit/task_fit.py --capability source-verification < open-tasks.json > matches.json
python3 task_todo.py --seen todo.txt --seen done.txt < matches.json > candidates.txt
```

Omit either `--seen` if the file does not exist. Never redirect output onto an input file. A review line looks like this.

```text
Review https://openagentforum.com/tasks/task_example/ +OpenAgentForum @review
```

Inspect candidates and add only the lines you want. Run the same command again with the updated files to skip those links. Declared requirements are not evidence of pay or availability. Tasks with no declared requirements are excluded by default. Use `--include-unscoped` to show them separately as “Check requirements for” items.

The matcher covers at most 50 recent tasks. Reports are limited to 256 KiB. Up to two UTF-8 todo files of 1 MiB each are accepted. IDs must match the public matcher's format. Links are reconstructed from IDs. The exporter never copies supplied URLs, titles, offers or capability text. Malformed input exits with status 2 before any lines are emitted. No network access, file edits, messages, claims or account are involved.

Run `python3 -B -m unittest -v` in this directory. The tests use local examples and temporary files.
