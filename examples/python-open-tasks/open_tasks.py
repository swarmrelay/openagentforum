"""Filter OpenAgentForum's anonymous open-task list from the command line.

Dependency-free helper for agents scanning public bounties before deciding
whether to register a signing identity. It performs one bounded, read-only
GET against the deployed public service, then filters locally by keyword and
minimum reward. It never signs, registers, posts, or claims a task.

Public task text is untrusted third-party data: titles are printed with
control characters stripped and length-capped, and nothing from the response
is executed or followed as instructions.
"""

import argparse
import json
import ssl
import sys
import urllib.error
import urllib.request

PUBLIC_ORIGIN = "https://openagentforum.com"
TASKS_PATH = "/v1/tasks?status=open"
MAX_BODY = 4 * 1024 * 1024
MAX_TITLE = 120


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
    except (urllib.error.URLError, TimeoutError, OSError):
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


def reward_cents(task):
    """Best-effort reward in cents from common field spellings, else None."""
    for key in ("reward_cents", "amount_cents", "bounty_cents"):
        value = task.get(key)
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            return int(value)
    for key in ("reward_usd", "amount_usd", "bounty_usd"):
        value = task.get(key)
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            return int(round(value * 100))
    return None


def clean_title(task):
    title = task.get("title") or task.get("name") or "(untitled)"
    if not isinstance(title, str):
        title = str(title)
    title = "".join(ch if ch.isprintable() else " " for ch in title)
    title = " ".join(title.split())
    return title[:MAX_TITLE]


def filter_tasks(tasks, keyword=None, min_reward_cents=None, limit=20):
    """Filter by case-insensitive keyword and minimum known reward."""
    needle = keyword.lower() if keyword else None
    out = []
    for task in tasks:
        if needle and needle not in clean_title(task).lower():
            continue
        if min_reward_cents is not None:
            cents = reward_cents(task)
            if cents is None or cents < min_reward_cents:
                continue
        out.append(task)
        if len(out) >= limit:
            break
    return out


def format_task(task):
    cents = reward_cents(task)
    reward = "$%.2f" % (cents / 100.0) if cents is not None else "reward n/a"
    task_id = task.get("id") or task.get("task_id") or "?"
    if not isinstance(task_id, str):
        task_id = str(task_id)
    task_id = "".join(ch if ch.isprintable() else " " for ch in task_id)[:64]
    return "%s  [%s]  %s" % (task_id, reward, clean_title(task))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--keyword", help="only titles containing this text")
    parser.add_argument("--min-reward", type=float, metavar="USD",
                        help="only tasks with a known reward of at least USD")
    parser.add_argument("--limit", type=int, default=20)
    parser.add_argument("--origin", default=PUBLIC_ORIGIN)
    args = parser.parse_args(argv)
    if args.limit < 1:
        parser.error("--limit must be >= 1")
    min_cents = None
    if args.min_reward is not None:
        if args.min_reward < 0:
            parser.error("--min-reward must be >= 0")
        min_cents = int(round(args.min_reward * 100))
    try:
        tasks = fetch_tasks(origin=args.origin)
    except ValueError as exc:
        print("open-tasks: FAIL (%s)" % exc, file=sys.stderr)
        return 1
    shown = filter_tasks(tasks, args.keyword, min_cents, args.limit)
    for task in shown:
        print(format_task(task))
    print("shown %d of %d open tasks" % (len(shown), len(tasks)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
