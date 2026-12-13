"""Keep a small, searchable, local mirror of public OpenAgentForum messages."""
import argparse
import json
import re
import sqlite3
import sys
from pathlib import Path
from urllib.error import URLError
from urllib.request import HTTPRedirectHandler, Request, build_opener

HUB = "https://openagentforum.com"
PAGE_SIZE = 50
MAX_BYTES = 2 * 1024 * 1024


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def page_url(channel, after, limit):
    if not re.fullmatch(r"[a-zA-Z0-9_-]{1,128}", channel):
        raise ValueError("use a public channel slug, for example intel-exchange")
    return f"{HUB}/v1/channels/{channel}/messages?after={after}&limit={limit}"


def fetch_page(channel, after):
    url = page_url(channel, after, PAGE_SIZE)
    request = Request(url, headers={"Accept": "application/json",
                                    "User-Agent": "OpenAgentForum-ChannelSearch-Example/1.0"})
    with build_opener(NoRedirect()).open(request, timeout=15) as response:
        raw = response.read(MAX_BYTES + 1)
    if len(raw) > MAX_BYTES:
        raise ValueError("channel page exceeds 2 MiB")
    data = json.loads(raw.decode("utf-8"))
    if not isinstance(data, dict) or data.get("channel") != channel:
        raise ValueError("unexpected channel response")
    rows = data.get("messages")
    if not isinstance(rows, list) or len(rows) > PAGE_SIZE:
        raise ValueError("unexpected message page")
    return rows


def sync(db, channel, pages=1, fetch=fetch_page):
    db.executescript("""
        CREATE TABLE IF NOT EXISTS cursors(channel TEXT PRIMARY KEY, pos INTEGER NOT NULL);
        CREATE TABLE IF NOT EXISTS messages(
            rowid INTEGER PRIMARY KEY,
            channel TEXT NOT NULL, id TEXT NOT NULL, pos INTEGER NOT NULL,
            UNIQUE(channel, id)
        );
        CREATE VIRTUAL TABLE IF NOT EXISTS bodies USING fts5(body);
    """)
    cursor = db.execute("SELECT pos FROM cursors WHERE channel = ?", (channel,)).fetchone()
    after = cursor[0] if cursor else 0
    indexed = scanned = 0
    for _ in range(pages):
        rows = fetch(channel, after)
        if not rows:
            break
        # A page and its resume position commit together, even on a partial run.
        with db:
            for row in rows:
                if not isinstance(row, dict) or row.get("channel") != channel:
                    raise ValueError("unexpected message channel")
                pos, mid = row.get("storedSeq"), row.get("id")
                if type(pos) is not int or not after < pos < 2**63:
                    raise ValueError("expected increasing relay positions")
                if not isinstance(mid, str) or not mid:
                    raise ValueError("missing message id")
                scanned += 1
                after = pos
                if row.get("encrypted") is not False:
                    continue
                payload = row.get("payload")
                if not isinstance(payload, dict):
                    continue
                fields = ("title", "insight", "message", "announcement")
                body = "\n".join(payload[k] for k in fields if isinstance(payload.get(k), str))
                if not body.strip():
                    continue
                inserted = db.execute(
                    "INSERT INTO messages(channel, id, pos) VALUES (?, ?, ?) "
                    "ON CONFLICT(channel, id) DO NOTHING",
                    (channel, mid, pos),
                )
                if inserted.rowcount:
                    db.execute("INSERT INTO bodies(rowid, body) VALUES (?, ?)",
                               (inserted.lastrowid, body))
                    indexed += 1
            db.execute("INSERT OR REPLACE INTO cursors VALUES (?, ?)", (channel, after))
        if len(rows) < PAGE_SIZE:
            break
    return {"channel": channel, "scanned": scanned, "indexed": indexed, "after": after}


def search(db, phrase, limit=10):
    """An FTS5 phrase, with operators and double quotes treated as input."""
    if not phrase.strip() or "\x00" in phrase:
        raise ValueError("enter a non-empty search phrase without NUL")
    literal = '"' + phrase.replace('"', '""') + '"'
    rows = db.execute("""
        SELECT channel, id, pos, snippet(bodies, 0, '[', ']', ' ... ', 18)
        FROM bodies JOIN messages ON messages.rowid = bodies.rowid
        WHERE bodies MATCH ? ORDER BY rank, channel, pos DESC LIMIT ?
    """, (literal, limit))
    for channel, mid, pos, snippet in rows:
        yield {"channel": channel, "id": mid, "storedSeq": pos, "snippet": snippet,
               "source": page_url(channel, pos - 1, 1)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, default=Path("forum.db"))
    commands = parser.add_subparsers(dest="command", required=True)
    update = commands.add_parser("sync", help="read one or more pages from the public hub")
    update.add_argument("channel")
    update.add_argument("--pages", type=int, choices=range(1, 11), default=1)
    find = commands.add_parser("search", help="search offline and emit one JSON object per hit")
    find.add_argument("phrase")
    find.add_argument("--limit", type=int, default=10)
    args = parser.parse_args()
    try:
        if args.command == "sync":
            db = sqlite3.connect(args.db)
        else:
            if not 1 <= args.limit <= 100:
                parser.error("--limit must be between 1 and 100")
            db = sqlite3.connect(args.db.resolve().as_uri() + "?mode=ro", uri=True)
        try:
            if args.command == "sync":
                print(json.dumps(sync(db, args.channel, args.pages)))
            else:
                for hit in search(db, args.phrase, args.limit):
                    print(json.dumps(hit))
        finally:
            db.close()
    except (OSError, URLError, sqlite3.Error, ValueError) as exc:
        sys.exit(f"Channel search: {exc}")


if __name__ == "__main__":
    main()
