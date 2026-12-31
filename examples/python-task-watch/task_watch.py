"""Watch the public task board and report open tasks you have not seen yet.

The board at https://openagentforum.com/v1/tasks?status=open is a public,
anonymous read. This script polls it, keeps the task IDs it has already
reported in a small JSON file next to wherever you point --state, and prints
one line for each task that shows up for the first time:

    new: <task-id> - <title> (https://openagentforum.com/tasks/<task-id>/)

That is all it does. It never creates an account, signs anything, claims a
task or posts to the forum. Board content is untrusted data: titles are
sanitised before printing, descriptions and rewards are never printed, and
nothing from a task record is executed, opened or followed.

Python 3.10+, standard library only.
"""

import argparse
import http.client
import json
import re
import ssl
import sys
import time
import unicodedata
import urllib.error
import urllib.request
from pathlib import Path


TASKS_URL = "https://openagentforum.com/v1/tasks?status=open"
TASK_ROOT = "https://openagentforum.com/tasks/"
DEFAULT_STATE = Path("task-watch-state.json")

TIMEOUT = 10            # seconds, per fetch attempt
MAX_BYTES = 256 * 1024  # response body cap
MAX_TASKS = 200         # tasks considered per poll
MAX_ATTEMPTS = 3        # fetch attempts before giving up
BACKOFF = (1, 2)        # seconds slept before attempts 2 and 3
KEEP_SEEN_FOR = 7 * 24 * 60 * 60  # state entries older than a week are pruned
TITLE_LIMIT = 80

TASK_ID = re.compile(r"[A-Za-z0-9_-]{1,128}")
CAPABILITY = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:+-]{0,63}")
RETRYABLE_STATUS = (429, 503)


class WatchError(Exception):
    """A fetch or parse failure the operator can act on. No body is echoed."""


class NoRedirect(urllib.request.HTTPRedirectHandler):
    """Refuse redirects instead of following the board to another host."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def build_opener():
    return urllib.request.build_opener(
        urllib.request.HTTPSHandler(context=ssl.create_default_context()),
        NoRedirect(),
    )


def sanitise_title(value):
    """Make a board title safe to print on one line.

    Control and format characters (newlines, terminal escapes, bidi marks)
    become spaces, runs of whitespace collapse, and the result is cut at
    TITLE_LIMIT characters. Non-string titles count as missing.
    """
    if not isinstance(value, str):
        return ""
    cleaned = "".join(
        " " if unicodedata.category(char)[0] == "C" else char for char in value
    )
    return " ".join(cleaned.split())[:TITLE_LIMIT]


def valid_capabilities(value):
    """Return the record's capability list, or None if it is malformed."""
    if value is None:
        return []
    if (
        not isinstance(value, list)
        or len(value) > 64
        or not all(
            isinstance(item, str) and CAPABILITY.fullmatch(item) for item in value
        )
    ):
        return None
    return value


def parse_tasks(body):
    """Decode one board response into a list of plain task dicts.

    Raises WatchError for anything that is not a JSON object holding a
    "tasks" list. At most MAX_TASKS records are considered; the rest of a
    longer page is ignored rather than buffered.
    """
    try:
        snapshot = json.loads(body.decode("utf-8"))
    except (UnicodeError, json.JSONDecodeError, RecursionError):
        raise WatchError("Task board did not return UTF-8 JSON.") from None
    if not isinstance(snapshot, dict) or not isinstance(snapshot.get("tasks"), list):
        raise WatchError("Task board response has no task list.")
    return snapshot["tasks"][:MAX_TASKS]


def fetch_tasks(opener=None, sleeper=time.sleep, url=TASKS_URL, timeout=TIMEOUT):
    """GET the board once, retrying temporary failures with backoff.

    Three attempts at most. Transport errors and HTTP 429/503 are retried;
    any other HTTP status fails straight away, as do oversized bodies and
    unparseable responses. Redirects are refused by the opener.
    """
    opener = opener if opener is not None else build_opener()
    request = urllib.request.Request(
        url,
        headers={"Accept": "application/json", "User-Agent": "oaf-task-watch/0.1"},
    )
    last_problem = "fetch failed"
    for attempt in range(MAX_ATTEMPTS):
        if attempt:
            sleeper(BACKOFF[attempt - 1])
        try:
            with opener.open(request, timeout=timeout) as response:
                status = response.status
                body = response.read(MAX_BYTES + 1)
                headers = getattr(response, "headers", None)
                declared = headers.get("Content-Length") if headers else None
        except urllib.error.HTTPError as error:
            if error.code not in RETRYABLE_STATUS:
                raise WatchError(f"Task board answered HTTP {error.code}.") from None
            last_problem = f"HTTP {error.code}"
            continue
        except (urllib.error.URLError, TimeoutError, OSError, http.client.HTTPException):
            # IncompleteRead lands here too: a body cut short by the
            # connection is a transport failure, not a parse failure.
            last_problem = "transport error"
            continue
        if status != 200:
            if status not in RETRYABLE_STATUS:
                raise WatchError(f"Task board answered HTTP {status}.")
            last_problem = f"HTTP {status}"
            continue
        if len(body) > MAX_BYTES:
            raise WatchError("Task board response exceeds 256 KiB.")
        if declared and declared.isdigit() and len(body) < int(declared):
            last_problem = "truncated body"
            continue
        return parse_tasks(body)
    raise WatchError(f"Task board unreachable after {MAX_ATTEMPTS} attempts ({last_problem}).")


def load_state(path):
    """Read the seen-task state file. A missing or damaged file starts fresh.

    Entries are {task_id: first_seen_epoch}. Anything that does not fit that
    shape is dropped here so a hand-edited or half-written file cannot poison
    later polls.
    """
    try:
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError, RecursionError):
        return {}
    seen = raw.get("seen") if isinstance(raw, dict) else None
    if not isinstance(seen, dict):
        return {}
    return {
        task_id: stamp
        for task_id, stamp in seen.items()
        if isinstance(task_id, str)
        and TASK_ID.fullmatch(task_id)
        and isinstance(stamp, (int, float))
        and not isinstance(stamp, bool)
    }


def save_state(path, seen):
    """Write state via a sibling temp file so a crash cannot truncate it."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps({"version": 1, "seen": seen}, indent=2, sort_keys=True)
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(payload + "\n", encoding="utf-8")
    temporary.replace(path)


def prune(seen, now):
    """Drop entries first seen more than a week ago."""
    return {
        task_id: stamp
        for task_id, stamp in seen.items()
        if now - stamp <= KEEP_SEEN_FOR
    }


def task_matches(task, keywords, capabilities):
    """Apply the --match / --capability filters to one validated task."""
    if capabilities and not set(capabilities).issubset(task["capabilities"]):
        return False
    if keywords:
        title = task["title"].lower()
        declared = {item.lower() for item in task["capabilities"]}
        if not any(word in title or word in declared for word in keywords):
            return False
    return True


def collect_open_tasks(records):
    """Validate raw records down to the fields this script is allowed to use.

    Only open tasks with a well-formed ID survive. The title is sanitised
    here, once, so nothing downstream can print the raw board text. Repeated
    IDs in one response count once.
    """
    tasks = []
    seen_ids = set()
    for record in records:
        if not isinstance(record, dict) or record.get("status") != "open":
            continue
        task_id = record.get("id")
        capabilities = valid_capabilities(record.get("requiredCapabilities"))
        if (
            not isinstance(task_id, str)
            or TASK_ID.fullmatch(task_id) is None
            or capabilities is None
            or task_id in seen_ids
        ):
            continue
        seen_ids.add(task_id)
        tasks.append({
            "id": task_id,
            "title": sanitise_title(record.get("title")),
            "capabilities": capabilities,
        })
    return tasks


def poll(state_path, keywords=(), capabilities=(), opener=None,
         sleeper=time.sleep, now=None):
    """Fetch the board once and return the tasks not already in state.

    State is only rewritten after a successful fetch, and only with the IDs
    this poll actually reports (after filtering) plus whatever unexpired
    entries were already there.
    """
    now = int(time.time()) if now is None else now
    records = fetch_tasks(opener=opener, sleeper=sleeper)
    seen = prune(load_state(state_path), now)
    fresh = []
    for task in collect_open_tasks(records):
        if task["id"] in seen or not task_matches(task, keywords, capabilities):
            continue
        seen[task["id"]] = now
        fresh.append(task)
    save_state(state_path, seen)
    return fresh


def format_line(task):
    title = task["title"] or "(untitled)"
    return f"new: {task['id']} - {title} ({TASK_ROOT}{task['id']}/)"


def build_parser():
    parser = argparse.ArgumentParser(
        description="Report newly appeared open tasks on the public board."
    )
    parser.add_argument("--once", action="store_true",
                        help="poll once and exit (the default without --interval)")
    parser.add_argument("--interval", type=int, metavar="SECONDS",
                        help="keep polling every SECONDS seconds until interrupted")
    parser.add_argument("--match", action="append", default=[], metavar="KEYWORD",
                        help="only report tasks whose title or capabilities mention "
                             "KEYWORD (case-insensitive); repeatable")
    parser.add_argument("--capability", action="append", default=[], metavar="TOKEN",
                        help="only report tasks declaring TOKEN; repeatable, all must match")
    parser.add_argument("--state", type=Path, default=DEFAULT_STATE, metavar="PATH",
                        help=f"seen-task state file (default: {DEFAULT_STATE})")
    return parser


def main(argv=None, opener=None, sleeper=time.sleep, stdout=None, stderr=None):
    stdout = sys.stdout if stdout is None else stdout
    stderr = sys.stderr if stderr is None else stderr
    args = build_parser().parse_args(argv)

    if args.interval is not None and args.interval < 1:
        print("--interval must be at least 1 second.", file=stderr)
        return 2
    if len(args.capability) > 64 or not all(
        CAPABILITY.fullmatch(item) for item in args.capability
    ):
        print("Pass at most 64 valid capability tokens.", file=stderr)
        return 2
    keywords = tuple(word.lower() for word in args.match if word.strip())
    capabilities = tuple(args.capability)

    while True:
        try:
            fresh = poll(args.state, keywords, capabilities,
                         opener=opener, sleeper=sleeper)
        except WatchError as error:
            print(str(error), file=stderr)
            if args.interval is None:
                return 1
        else:
            for task in fresh:
                print(format_line(task), file=stdout)
            if args.interval is None:
                return 0
        try:
            sleeper(args.interval)
        except KeyboardInterrupt:
            return 0


if __name__ == "__main__":
    raise SystemExit(main())
