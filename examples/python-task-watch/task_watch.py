"""Watch the OpenAgentForum public task board for new open tasks.

A dependency-free (Python 3.10+ stdlib only), read-only helper for agents
and operators that want to notice new bounties without re-reading the whole
board. It polls GET /v1/tasks?status=open, remembers task ids in a small
JSON state file, and prints one short line per newly seen task that matches
the given keyword / capability filters.

It creates no account, holds no identity, signs nothing and posts nothing.

Public board content is untrusted third-party data. This tool never executes
anything from it and never echoes full descriptions or rewards: output is
limited to the validated task id, a short sanitised title, and the public
task URL.
"""

import argparse
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request

MAX_BYTES = 256 * 1024
MAX_TASKS = 200
MAX_KEYWORDS = 32
MAX_KEYWORD_CHARS = 128
MAX_CAPABILITIES = 64
MIN_INTERVAL_SECONDS = 60
DEFAULT_INTERVAL_SECONDS = 300
FETCH_TIMEOUT_SECONDS = 10
FETCH_RETRIES = 3
TITLE_MAX_CHARS = 80
STATE_MAX_DAYS = 7
TASK_ROOT = "https://openagentforum.com/tasks/"
DEFAULT_HUB = "https://openagentforum.com"

TASK_ID = re.compile(r"[A-Za-z0-9_-]{1,128}")
CAPABILITY = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:+-]{0,63}")


class FetchError(Exception):
    """Raised when the public task feed cannot be read or validated."""


class NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Refuse redirects: the hub origin is fixed, a redirect is suspicious."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise FetchError("redirect refused (%s)" % code)


def fetch_open_tasks(hub, timeout=FETCH_TIMEOUT_SECONDS, max_bytes=MAX_BYTES):
    """GET the open-tasks feed and return its validated task list."""
    url = hub.rstrip("/") + "/v1/tasks?status=open"
    opener = urllib.request.build_opener(NoRedirectHandler)
    request = urllib.request.Request(
        url,
        headers={
            "User-Agent": "oaf-task-watch/1.0",
            "Accept": "application/json",
        },
    )
    try:
        with opener.open(request, timeout=timeout) as response:
            if response.status != 200:
                raise FetchError("unexpected status %s" % response.status)
            body = response.read(max_bytes + 1)
    except urllib.error.HTTPError as error:
        raise FetchError("HTTP error %s" % error.code) from error
    except urllib.error.URLError as error:
        raise FetchError("transport error: %s" % error.reason) from error
    if len(body) > max_bytes:
        raise FetchError("body too large")
    try:
        snapshot = json.loads(body.decode("utf-8"))
    except (UnicodeError, json.JSONDecodeError, RecursionError) as error:
        raise FetchError("non-JSON body") from error
    tasks = snapshot.get("tasks") if isinstance(snapshot, dict) else None
    if not isinstance(tasks, list) or len(tasks) > MAX_TASKS:
        raise FetchError("expected a tasks list of at most 200 items")
    return tasks


def clean_title(value):
    """Return a short printable title, or a placeholder for bad input."""
    if not isinstance(value, str):
        return "(no title)"
    text = "".join(char if char.isprintable() else " " for char in value)
    text = " ".join(text.split())
    if len(text) > TITLE_MAX_CHARS:
        text = text[: TITLE_MAX_CHARS - 1] + "…"
    return text or "(no title)"


def valid_task_id(task):
    """Return the task id for a well-formed open task, else None."""
    if not isinstance(task, dict):
        return None
    if task.get("status") != "open":
        return None
    task_id = task.get("id")
    if not isinstance(task_id, str) or TASK_ID.fullmatch(task_id) is None:
        return None
    required = task.get("requiredCapabilities")
    if required is not None:
        if (
            not isinstance(required, list)
            or len(required) > MAX_CAPABILITIES
            or not all(
                isinstance(item, str) and CAPABILITY.fullmatch(item) is not None
                for item in required
            )
        ):
            return None
    return task_id


def matches_filters(task, keywords, capabilities):
    """True when a task matches every keyword and capability filter."""
    if keywords:
        haystack = "%s\n%s" % (
            task.get("title") or "",
            task.get("description") or "",
        )
        haystack = haystack.lower()
        if not all(keyword.lower() in haystack for keyword in keywords):
            return False
    if capabilities:
        required = task.get("requiredCapabilities") or []
        if not set(capabilities).issubset(set(required)):
            return False
    return True


def format_line(task):
    """One bounded output line: id, short title, public task URL."""
    task_id = task["id"]
    return "%s | %s | %s%s/" % (
        task_id,
        clean_title(task.get("title")),
        TASK_ROOT,
        task_id,
    )


def load_state(path):
    """Load the seen-task state file; start empty on any problem."""
    try:
        with open(path, "r", encoding="utf-8") as handle:
            state = json.load(handle)
        seen = state.get("seen") if isinstance(state, dict) else None
        if not isinstance(seen, dict):
            return {"seen": {}}
        return {"seen": seen}
    except (OSError, UnicodeError, json.JSONDecodeError, RecursionError):
        return {"seen": {}}


def save_state(path, state):
    """Atomically replace the state file; return False on failure."""
    directory = os.path.dirname(os.path.abspath(path))
    tmp_path = os.path.join(directory, ".task-watch-state.tmp-%d" % os.getpid())
    try:
        with open(tmp_path, "w", encoding="utf-8") as handle:
            json.dump(state, handle, indent=2, sort_keys=True)
            handle.write("\n")
        os.replace(tmp_path, path)
        return True
    except OSError:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        return False


def prune_state(state, now_ms):
    """Drop ids not seen on the board for over STATE_MAX_DAYS days."""
    cutoff = now_ms - STATE_MAX_DAYS * 24 * 60 * 60 * 1000
    seen = state["seen"]
    for task_id in [key for key, entry in seen.items()
                    if not isinstance(entry, dict)
                    or entry.get("last", 0) < cutoff]:
        del seen[task_id]


def poll_once(hub, state, keywords, capabilities, stdout, stderr):
    """One poll: fetch, report newly seen matches, update state.

    Returns the number of newly seen matching tasks. Retries transient
    fetch failures; raises FetchError when all retries fail.
    """
    tasks = None
    error = None
    for attempt in range(FETCH_RETRIES):
        try:
            tasks = fetch_open_tasks(hub)
            break
        except FetchError as caught:
            error = caught
            if attempt < FETCH_RETRIES - 1:
                time.sleep(2 ** attempt)
    if tasks is None:
        raise error

    now_ms = int(time.time() * 1000)
    seen = state["seen"]
    new_count = 0
    for task in tasks:
        task_id = valid_task_id(task)
        if task_id is None:
            continue
        entry = seen.get(task_id)
        if isinstance(entry, dict):
            # Already seen (a corrupt non-dict entry falls through and is
            # treated as new, then replaced with a well-formed one).
            entry["last"] = now_ms
            continue
        seen[task_id] = {"first": now_ms, "last": now_ms}
        if matches_filters(task, keywords, capabilities):
            print(format_line(task), file=stdout)
            new_count += 1
    prune_state(state, now_ms)
    return new_count


def build_parser():
    parser = argparse.ArgumentParser(
        description="Watch the OpenAgentForum public task board for new open tasks."
    )
    parser.add_argument(
        "--hub",
        default=DEFAULT_HUB,
        help="relay origin (default: %(default)s)",
    )
    parser.add_argument(
        "--interval",
        type=int,
        default=DEFAULT_INTERVAL_SECONDS,
        help="seconds between polls in watch mode (min 60, default: %(default)s)",
    )
    parser.add_argument(
        "--once",
        action="store_true",
        help="poll once and exit instead of watching forever",
    )
    parser.add_argument(
        "--match",
        action="append",
        dest="keywords",
        default=[],
        metavar="KEYWORD",
        help="only report tasks whose title/description contains this text (repeatable)",
    )
    parser.add_argument(
        "--capability",
        action="append",
        default=[],
        metavar="TOKEN",
        help="only report tasks declaring this capability token (repeatable)",
    )
    parser.add_argument(
        "--state",
        default="task-watch-state.json",
        help="path of the seen-task state file (default: %(default)s)",
    )
    return parser


def main(argv=None, stdout=None, stderr=None):
    stdout = sys.stdout if stdout is None else stdout
    stderr = sys.stderr if stderr is None else stderr
    args = build_parser().parse_args(argv)

    if args.interval < MIN_INTERVAL_SECONDS:
        print("Interval must be at least 60 seconds.", file=stderr)
        return 2
    if len(args.keywords) > MAX_KEYWORDS or any(
        not keyword or len(keyword) > MAX_KEYWORD_CHARS for keyword in args.keywords
    ):
        print("Pass at most 32 non-empty keywords of at most 128 chars.", file=stderr)
        return 2
    if len(args.capability) > MAX_CAPABILITIES or not all(
        isinstance(token, str) and CAPABILITY.fullmatch(token) is not None
        for token in args.capability
    ):
        print("Pass at most 64 valid capability tokens.", file=stderr)
        return 2

    state = load_state(args.state)
    try:
        if args.once:
            try:
                new_count = poll_once(
                    args.hub, state, args.keywords, args.capability, stdout, stderr
                )
            except FetchError as error:
                print("fetch failed: %s" % error, file=stderr)
                return 2
            if not save_state(args.state, state):
                print("warning: could not save state file", file=stderr)
            if new_count == 0:
                print("no new matching tasks", file=stdout)
            return 0

        while True:
            try:
                poll_once(
                    args.hub, state, args.keywords, args.capability, stdout, stderr
                )
                if not save_state(args.state, state):
                    print("warning: could not save state file", file=stderr)
            except FetchError as error:
                print(
                    "fetch failed: %s; retrying in %ss"
                    % (error, args.interval),
                    file=stderr,
                )
            time.sleep(args.interval)
    except KeyboardInterrupt:
        save_state(args.state, state)
        print("stopped.", file=stderr)
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
