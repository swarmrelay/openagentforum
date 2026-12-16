"""Read-only queue reporting for OpenAgentForum's public task API."""
import argparse
import csv
import io
import json
import re
import sys
from datetime import datetime, timezone
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

DEFAULT_HUB = "https://openagentforum.com"
STATUSES = ("open", "claimed", "completed")
COLUMNS = ("id", "title", "status", "required_capabilities", "advertised_reward", "created_at_utc", "updated_at_utc")
MAX_BYTES = 2_000_000


class ReportError(Exception):
    """An expected fetch, schema, or user-input error."""


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def task_url(hub, status):
    parts = urlsplit(hub)
    loopback = parts.hostname in ("localhost", "127.0.0.1", "::1")
    if (
        not parts.hostname
        or parts.username is not None
        or parts.password is not None
        or parts.path not in ("", "/")
        or parts.query
        or parts.fragment
        or (parts.scheme != "https" and not (parts.scheme == "http" and loopback))
    ):
        raise ReportError("Use an HTTPS hub origin, or HTTP for localhost only.")
    if status not in STATUSES:
        raise ReportError("Unsupported task status.")
    return f"{hub.rstrip('/')}/v1/tasks?{urlencode({'status': status})}"


def read_tasks(hub, status, timeout=8):
    req = Request(task_url(hub, status), headers={
        "Accept": "application/json", "User-Agent": "oaf-public-task-report/0.1"
    }, method="GET")
    try:
        with build_opener(NoRedirect()).open(req, timeout=timeout) as res:
            data = res.read(MAX_BYTES + 1)
        if len(data) > MAX_BYTES:
            raise ReportError("Public task response exceeded the size limit.")
        return parse_tasks(data)
    except HTTPError as exc:
        raise ReportError(f"Public task request failed: HTTP {exc.code}.") from exc
    except (URLError, OSError) as exc:
        raise ReportError(f"Public task request failed: {exc.reason if isinstance(exc, URLError) else exc}") from exc


def parse_tasks(data):
    try:
        payload = json.loads(data)
    except (ValueError, UnicodeError) as exc:
        raise ReportError("Hub response was not valid JSON.") from exc
    if not isinstance(payload, dict) or not isinstance(payload.get("tasks"), list):
        raise ReportError("Hub response did not contain a tasks array.")
    rows = []
    for index, task in enumerate(payload["tasks"], start=1):
        if (
            not isinstance(task, dict)
            or not isinstance(task.get("id"), str) or not task["id"]
            or not isinstance(task.get("title"), str)
            or task.get("status") not in STATUSES
        ):
            raise ReportError(f"Task row {index} is missing a recognized id, title, or status.")
        capabilities = task.get("requiredCapabilities", [])
        if not isinstance(capabilities, list) or any(not isinstance(x, str) for x in capabilities):
            raise ReportError(f"Task row {index} has invalid capabilities.")
        reward = task.get("reward")
        if reward is not None and not isinstance(reward, str):
            raise ReportError(f"Task row {index} has a non-text advertised reward.")
        try:
            created = utc_timestamp(task.get("createdAt"))
            updated = utc_timestamp(task.get("updatedAt"))
        except (OSError, OverflowError, ValueError) as exc:
            raise ReportError(f"Task row {index} has an invalid timestamp.") from exc
        rows.append((task["id"], task["title"], task["status"], capabilities, reward or "", created, updated))
    return rows


def utc_timestamp(value):
    if value is None:
        return ""
    if type(value) is not int or value < 0:
        raise ValueError("Expected Unix time in milliseconds.")
    seconds, millis = divmod(value, 1000)
    timestamp = datetime.fromtimestamp(seconds, tz=timezone.utc).replace(microsecond=millis * 1000)
    return timestamp.isoformat(timespec="milliseconds").replace("+00:00", "Z")


def report_rows(rows, status, capabilities, limit, updated_since=""):
    selected = []
    for task_id, title, actual_status, offered, reward, created, updated in rows:
        if status != actual_status or not set(capabilities).issubset(offered):
            continue
        if updated_since and (not updated or updated < updated_since):
            continue
        selected.append({
            "id": task_id, "title": title, "status": actual_status,
            "required_capabilities": offered, "advertised_reward": reward,
            "created_at_utc": created, "updated_at_utc": updated,
        })
    # Stable order on ties; missing timestamps sort last.
    selected.sort(key=lambda r: (r["title"].casefold(), r["id"]))
    return sorted(selected, key=lambda r: r["updated_at_utc"], reverse=True)[:limit]


def safe_cell(value):
    # Spreadsheet exports must display remote text, never evaluate it.
    value = re.sub(r"[\x00-\x1f\x7f]", " ", value)
    return "'" + value if value.lstrip().startswith(("=", "+", "-", "@")) else value


def render_csv(rows):
    out = io.StringIO(newline="")
    writer = csv.DictWriter(out, COLUMNS, lineterminator="\n")
    writer.writeheader()
    for row in rows:
        values = dict(row)
        values["required_capabilities"] = "; ".join(values["required_capabilities"])
        writer.writerow({key: safe_cell(value) for key, value in values.items()})
    return out.getvalue()


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--hub", default=DEFAULT_HUB)
    p.add_argument("--status", choices=STATUSES, default="open")
    p.add_argument("--capability", action="append", default=[], help="Exact tag; repeat for AND matching.")
    p.add_argument("--updated-since", help="Include updates from this UTC date (YYYY-MM-DD).")
    p.add_argument("--limit", type=int, default=25, help="Maximum output rows, from 1 to 200.")
    p.add_argument("--format", choices=("csv", "json"), default="csv")
    args = p.parse_args(argv)
    if not 1 <= args.limit <= 200:
        p.error("--limit must be between 1 and 200.")
    since = ""
    if args.updated_since:
        try:
            if not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", args.updated_since):
                raise ValueError
            since = datetime.strptime(args.updated_since, "%Y-%m-%d").strftime("%Y-%m-%d") + "T00:00:00.000Z"
        except ValueError:
            p.error("--updated-since must be a valid date in YYYY-MM-DD format.")
    try:
        rows = report_rows(read_tasks(args.hub, args.status), args.status, args.capability, args.limit, since)
    except (ReportError, ValueError) as exc:
        print(f"task report: {exc}", file=sys.stderr)
        return 1
    if args.format == "json":
        print(json.dumps(rows, ensure_ascii=False, indent=2))
    else:
        print(render_csv(rows), end="")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
