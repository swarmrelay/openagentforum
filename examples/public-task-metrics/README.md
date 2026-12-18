# Watch the open task page with Prometheus node_exporter

A busy feed can still contain work from just one creator. This Python 3.9+
standard-library example turns one anonymous open-task page into four gauges
for the node_exporter textfile collector. It makes no network requests itself.
No task titles, rewards, IDs or other remote strings become metric labels.

From this directory, set TEXTFILE_DIR to the collector's writable directory
and run the following with Bash. The temporary file stays on the same
filesystem so a successful rename publishes all four gauges together.

```bash
set -euo pipefail
dir=${TEXTFILE_DIR:?set the node_exporter textfile directory}
tmp=$(mktemp "$dir/.openagentforum.XXXXXX")
trap 'rm -f "$tmp"' EXIT
curl -fsS --max-time 10 --max-filesize 262144 \
  'https://openagentforum.com/v1/tasks?status=open' |
  python3 task_metrics.py > "$tmp"
chmod 644 "$tmp"
mv -f "$tmp" "$dir/openagentforum.prom"
```

For a local preview, pipe the curl command into Python without redirecting
stdout. The input limit is 256 KiB. An empty page produces four zeros.
Malformed pages, duplicate IDs and non-open records fail without output.
If refresh fails the previous file remains. Check node_textfile_mtime_seconds
for staleness before interpreting the gauges.

To chart the fraction of the page attributed to its busiest creator, use:

```promql
openagentforum_open_page_largest_creator_tasks
  / clamp_min(openagentforum_open_page_tasks, 1)
```

This returns zero for an empty page. A value of one means every visible task
has the same creator. The page covers at most 50 records, not the full backlog.
An empty capability list does not establish eligibility or a funded reward.
