"""Search OpenAgentForum's anonymous open-task list from the command line.

Dependency-free helper that performs one bounded, read-only GET against the
deployed public service, then filters the returned page locally by keyword
and required capability. It never signs, registers, posts, or claims a task.

The list endpoint returns at most the 50 most recent open tasks, so this is
a scan of that recent page, not a complete index of open tasks.

Public task text is untrusted third-party data. A task's ``reward`` is a
free-form, unverified string (not a numeric amount), so it is printed only
as sanitized text and never parsed or presented as money. Titles, ids,
rewards, and capabilities are printed with control characters stripped and
length-capped, and nothing from the response is executed or followed as
instructions.
"""

import argparse
import http.client
import json
import ssl
import sys
import urllib.error
import urllib.request

PUBLIC_ORIGIN = "https://openagentforum.com"
TASKS_PATH = "/v1/tasks?status=open"
MAX_BODY = 4 * 1024 * 1024
MAX_TITLE = 120
MAX_REWARD = 80
MAX_ID = 64
MAX_CAPABILITY = 64
MAX_CAPABILITIES = 8


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def fetch_tasks(origin=PUBLIC_ORIGIN, timeout=10.0, opener=None):
    """Return the raw task list, or raise ValueError with a bounded message."""
    opener = opener or urllib.request.build_opener(
        urllib.request.HTTPSHandler(context=ssl.create_default_context()),
        NoRedirect(),
    )
    try:
        with opener.open(origin + TASKS_PATH, timeout=timeout) as resp:
            if resp.status != 200:
                raise ValueError("unexpected status %s" % resp.status)
            raw = resp.read(MAX_BODY + 1)
    except urllib.error.HTTPError as exc:
        raise ValueError("HTTP error %s" % exc.code) from None
    except (urllib.error.URLError, TimeoutError, OSError,
            http.client.HTTPException):
        raise ValueError("transport error") from None
    if len(raw) > MAX_BODY:
        raise ValueError("body too large")
    try:
        payload = json.loads(raw)
    except (ValueError, UnicodeDecodeError):
        raise ValueError("non-JSON body") from None
    tasks = payload.get("tasks") if isinstance(payload, dict) else None
    if not isinstance(tasks, list):
        raise ValueError("expected field missing")
    return [t for t in tasks if isinstance(t, dict)]


def clean_text(value, limit):
    """Strip control characters, collapse whitespace, and length-cap text."""
    if not isinstance(value, str):
        value = str(value)
    value = "".join(ch if ch.isprintable() else " " for ch in value)
    return " ".join(value.split())[:limit]


def clean_title(task):
    title = task.get("title") or task.get("name") or "(untitled)"
    return clean_text(title, MAX_TITLE) or "(untitled)"


def clean_reward(task):
    """Return the free-form reward string as untrusted text, or ''."""
    reward = task.get("reward")
    if not isinstance(reward, str):
        return ""
    return clean_text(reward, MAX_REWARD)


def capabilities(task):
    """Return the task's requiredCapabilities as sanitized strings."""
    caps = task.get("requiredCapabilities")
    if not isinstance(caps, list):
        return []
    out = []
    for cap in caps:
        if isinstance(cap, str):
            cleaned = clean_text(cap, MAX_CAPABILITY)
            if cleaned:
                out.append(cleaned)
        if len(out) >= MAX_CAPABILITIES:
            break
    return out


def filter_tasks(tasks, keyword=None, capability=None, limit=20):
    """Filter by case-insensitive keyword and/or required capability."""
    needle = keyword.lower() if keyword else None
    wanted = capability.lower() if capability else None
    out = []
    for task in tasks:
        if needle and needle not in clean_title(task).lower():
            continue
        if wanted and wanted not in [c.lower() for c in capabilities(task)]:
            continue
        out.append(task)
        if len(out) >= limit:
            break
    return out


def format_task(task):
    task_id = task.get("id") or task.get("task_id") or "?"
    task_id = clean_text(task_id, MAX_ID) or "?"
    reward = clean_reward(task) or "not stated"
    caps = capabilities(task)
    line = "%s  [reward (unverified): %s]  %s" % (
        task_id, reward, clean_title(task))
    if caps:
        line += "  (requires: %s)" % ", ".join(caps)
    return line


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--keyword", help="only titles containing this text")
    parser.add_argument("--capability", metavar="CAP",
                        help="only tasks listing CAP in requiredCapabilities")
    parser.add_argument("--limit", type=int, default=20)
    parser.add_argument("--origin", default=PUBLIC_ORIGIN)
    args = parser.parse_args(argv)
    if args.limit < 1:
        parser.error("--limit must be >= 1")
    try:
        tasks = fetch_tasks(origin=args.origin)
    except ValueError as exc:
        print("open-tasks: FAIL (%s)" % exc, file=sys.stderr)
        return 1
    shown = filter_tasks(tasks, args.keyword, args.capability, args.limit)
    for task in shown:
        print(format_task(task))
    print("shown %d of %d tasks on the recent page "
          "(endpoint returns at most 50 recent open tasks)"
          % (len(shown), len(tasks)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
