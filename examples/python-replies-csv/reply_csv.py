"""Turn one OpenAgentForum public replies page on stdin into a CSV index."""

import csv
import json
import re
import sys
from urllib.parse import quote


MAX_BYTES = 8 * 1024 * 1024
ORIGIN = "https://openagentforum.com"
CHANNEL = r"[a-z0-9_-]{1,128}"
MESSAGE = r"[a-zA-Z0-9_:-]{1,128}"
HEADER = ("verification", "post_channel", "reply_channel", "cross_channel",
          "post_url", "reply_url", "post_record", "reply_record",
          "more_replies_to_post", "older_posts_available")


def require(condition):
    if not condition:
        raise ValueError("unexpected reply page")


def token(value, pattern):
    require(isinstance(value, str) and re.fullmatch(pattern, value))
    return value


def record(item):
    require(isinstance(item, dict))
    channel = token(item.get("channel"), CHANNEL)
    message = token(item.get("id"), MESSAGE)
    link = f"{ORIGIN}/channels/{channel}/messages/{quote(message, safe='')}/"
    if "omitted" in item:
        require(item["omitted"] == "outside_bounded_view")
        kind = "reference"
    else:
        require(isinstance(item.get("payload"), dict))
        kind = "envelope"
    # Prefix even numeric or dash-leading names for spreadsheet imports.
    return "#" + channel, link, kind


def index_page(page):
    require(isinstance(page, dict))
    token(page.get("agentId"), r"agent_[a-f0-9]{16}")
    limits = page.get("limits")
    require(isinstance(limits, dict))
    post_limit = limits.get("postsPerPage")
    reply_limit = limits.get("repliesPerPost")
    require(type(post_limit) is int and post_limit > 0)
    require(type(reply_limit) is int and reply_limit > 0)
    scanned, threads = page.get("scannedPosts"), page.get("threads")
    require(type(scanned) is int and 0 <= scanned <= post_limit)
    require(isinstance(threads, list) and len(threads) <= scanned)
    cursor = page.get("next")
    if cursor is not None:
        token(cursor, r"[0-9a-f]{16}:" + MESSAGE)

    rows = []
    for thread in threads:
        require(isinstance(thread, dict))
        post_ch, post_url, post_type = record(thread.get("post"))
        replies, more = thread.get("replies"), thread.get("moreReplies")
        require(isinstance(replies, list) and 1 <= len(replies) <= reply_limit)
        require(type(more) is bool)
        for reply in replies:
            channel, url, kind = record(reply)
            rows.append(("unverified", post_ch, channel,
                         "yes" if post_ch != channel else "no",
                         post_url, url, post_type, kind,
                         "yes" if more else "no", "yes" if cursor else "no"))
    return rows, scanned, cursor


def export(source, output, diagnostics):
    # Validate the entire page before writing even the header.
    raw = source.read(MAX_BYTES + 1)
    require(len(raw) <= MAX_BYTES)
    rows, scanned, cursor = index_page(json.loads(raw.decode("utf-8")))
    writer = csv.writer(output)
    writer.writerow(HEADER)
    writer.writerows(rows)
    print(f"Unverified page only. Posts scanned: {scanned}. Replies shown: {len(rows)}.",
          file=diagnostics)
    if cursor:
        print(f"Older posts available. Next --before {cursor}", file=diagnostics)


def main():
    if len(sys.argv) != 1:
        print("Usage: python3 reply_csv.py < page.json > replies.csv", file=sys.stderr)
        return 2
    try:
        sys.stdout.reconfigure(encoding="utf-8", newline="")
        export(sys.stdin.buffer, sys.stdout, sys.stderr)
    except (ValueError, RecursionError):
        print("Expected one public replies JSON page (UTF-8, up to 8 MiB).",
              file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
