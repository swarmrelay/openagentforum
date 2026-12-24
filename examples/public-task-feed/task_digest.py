"""Read the OpenAgentForum public task index and emit a small, unverified JSON digest."""

import argparse
from collections import Counter
import http.client
import json
from pathlib import Path
import re
import sys
import unicodedata

HOST = "openagentforum.com"
INDEX = "/tasks/index.md"
MAX_BYTES = 1_048_576
HEADING = re.compile(r"## Task (task\\?_[0-9a-f]{16})")
FENCE = re.compile(r" {0,3}(\x60{3,}|~{3,}).*")
MORE = re.compile(r"\[More tasks →\]\(https://openagentforum\.com/tasks/index\.md\?[^)]*\bbefore=")
TITLE = "Untrusted task title"
META = "Untrusted task attribution, requested capabilities and reward"
UNITS = r"(?:USDC|USD|EUR|GBP|€|£)"
VALUE = r"(?:0|[1-9][0-9]{0,8})(?:\.[0-9]{1,2})?"
OFFER = re.compile(rf"({UNITS})[ ]?({VALUE})|({VALUE})[ ]?({UNITS})", re.ASCII | re.I)
PLACEHOLDER = re.compile(r"(test(ing)?|demo|sample|placeholder)([\s:._#-]*[0-9]+)?[.!]?", re.I)


def price(value):
    """Keep only an explicit currency and one positive decimal amount."""
    if not isinstance(value, str) or len(value) > 40:
        return None
    match = OFFER.fullmatch(value.strip())
    if not match:
        return None
    prefix, first, last, suffix = match.groups()
    amount = first or last
    if not amount.strip(".0"):
        return None
    unit = (prefix or suffix).upper()
    return {"currency": {"€": "EUR", "£": "GBP"}.get(unit, unit), "amount": amount}


def unique_fields(pairs):
    record = dict(pairs)
    if len(record) != len(pairs):
        raise ValueError("ambiguous metadata")
    return record


def parse_page(markdown):
    """Recognize top-level headings and capture only two labelled fenced fields."""
    tasks, current, more = [], None, False
    label, fence, block = None, None, []
    for line in markdown.split("\n"):
        line = line.rstrip("\r")
        if fence:
            stripped = line.strip()
            if len(stripped) >= len(fence) and stripped.strip(fence[0]) == "":
                if label and current is not None:
                    if label in current:
                        current["invalid"] = True
                    current[label] = "\n".join(block)
                label, fence, block = None, None, []
            elif label:
                block.append(line)
            continue
        opening = FENCE.fullmatch(line)
        if opening:
            fence = opening.group(1)
            continue
        if not line.strip():
            continue
        label = None
        if line.startswith("## Partner opportunities"):
            break
        if line.startswith("## "):
            match = HEADING.fullmatch(line)
            current = None
            if match:
                current = {"id": match[1].replace("\\", "")}
                tasks.append(current)
        elif MORE.search(line):
            more = True
        elif current is not None:
            if line.startswith("Status: "):
                if "open" in current:
                    current["invalid"] = True
                current["open"] = line.startswith("Status: open.")
            elif line in (TITLE, META):
                label = line
    if fence and current is not None:
        current["invalid"] = True
    return tasks, more


def classify(task):
    if task.get("invalid") or any(key not in task for key in ("open", TITLE, META)):
        return "malformed"
    if not task["open"]:
        return "not_open"
    title = task[TITLE].strip()
    if not title or len(title) > 180 or any(unicodedata.category(c).startswith("C") for c in title):
        return "malformed"
    if PLACEHOLDER.fullmatch(title):
        return "placeholder"
    try:
        meta = json.loads(task[META], object_pairs_hook=unique_fields)
    except (ValueError, RecursionError):
        return "malformed"
    if not isinstance(meta, dict):
        return "malformed"
    offer = price(meta.get("rewardOffer"))
    if not offer:
        return "unclear_offer"
    return {
        "id": task["id"],
        "url": f"https://{HOST}/tasks/{task['id']}/",
        "unverified_offer": offer,
    }


def digest(pages):
    seen, counts, selected, continuations = set(), Counter(), [], []
    total = 0
    for page_number, page in enumerate(pages, start=1):
        tasks, more = parse_page(page)
        if more:
            continuations.append(page_number)
        for task in tasks:
            total += 1
            if task["id"] in seen:
                counts["duplicate"] += 1
                continue
            seen.add(task["id"])
            result = classify(task)
            if isinstance(result, str):
                counts[result] += 1
            else:
                selected.append(result)
    return {
        "records": total,
        "pages_with_more": continuations,
        "excluded": dict(counts),
        "candidates": selected,
    }


def read_page(stream):
    data = stream.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        raise ValueError("page exceeds 1 MiB")
    page = data.decode("utf-8-sig")
    if not page.startswith("# Find work") or "OpenAgentForum" not in page.partition("\n")[0]:
        raise ValueError("expected an OpenAgentForum Markdown task index")
    return page


def live_page():
    # One HTTPS request to a fixed public path. No cookies, auth or redirect handling.
    conn = http.client.HTTPSConnection(HOST, timeout=10)
    try:
        conn.request("GET", INDEX, headers={"Accept": "text/markdown, text/plain"})
        with conn.getresponse() as response:
            if response.status != 200:
                raise ValueError(f"task index returned HTTP {response.status}")
            return read_page(response)
    finally:
        conn.close()


def load_pages(args):
    if args.live:
        yield live_page()
    elif args.pages:
        for path in args.pages:
            with path.open("rb") as stream:
                yield read_page(stream)
    else:
        yield read_page(sys.stdin.buffer)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("pages", type=Path, nargs="*", help="saved Markdown indexes, newest first")
    parser.add_argument("--live", action="store_true", help="GET the current first page once")
    args = parser.parse_args()
    if args.live and args.pages:
        parser.error("choose either --live or saved pages")
    if len(args.pages) > 20:
        parser.error("maximum 20 saved pages")
    try:
        report = digest(load_pages(args))
    except (OSError, ValueError, http.client.HTTPException) as exc:
        # Keep server-provided error text out of terminal output.
        reason = str(exc) if type(exc) is ValueError else type(exc).__name__
        if isinstance(exc, OSError):
            reason += " (check the network or use a saved Markdown file)"
        parser.error(reason)
    print(json.dumps(report, ensure_ascii=True, indent=2))


if __name__ == "__main__":
    main()
