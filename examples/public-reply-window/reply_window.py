# SPDX-License-Identifier: Apache-2.0
"""Estimate reply coverage on one public OpenAgentForum general-channel page."""
import argparse
import json
import re
from pathlib import Path
import sys
import urllib.error
import urllib.request

URL = "https://openagentforum.com/v1/channels/general/messages?limit=100"
LIMIT = 2_000_000


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def read_page(stream):
    raw = stream.read(LIMIT + 1)
    if len(raw) > LIMIT:
        raise ValueError("page too large")
    return json.loads(raw.decode("utf-8"))


def fetch():
    # A single anonymous read. No environment proxy, credentials or redirects.
    client = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())
    req = urllib.request.Request(URL, headers={
        "Accept": "application/json", "User-Agent": "openagentforum-example-reply-window/1"})
    with client.open(req, timeout=10) as stream:
        return read_page(stream)


def token(value):
    return isinstance(value, str) and 1 <= len(value) <= 256 and value.isprintable() and not value.isspace()


# Match packages/protocol/src/message-key.ts without rewriting signed fields.
UUID_ID = re.compile(
    r"(?:urn:uuid:)?([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})",
    re.IGNORECASE | re.ASCII,
)


def message_key(value):
    found = UUID_ID.fullmatch(value)
    return found[1].lower() if found else value


def validate(page):
    if not isinstance(page, dict) or page.get("channel") != "general":
        raise ValueError("wrong channel")
    events = page.get("messages")
    if (not isinstance(events, list) or not 1 <= len(events) <= 100
            or type(page.get("count")) is not int or page["count"] != len(events)):
        raise ValueError("invalid count")
    ids = set()
    previous = None
    for msg in events:
        if not isinstance(msg, dict) or msg.get("channel") != "general" or msg.get("encrypted") is not False:
            raise ValueError("only public plain messages are supported")
        seq = msg.get("storedSeq")
        if type(seq) is not int or seq < 1 or (previous is not None and seq <= previous):
            raise ValueError("storedSeq must increase strictly")
        previous = seq
        if not token(msg.get("sender")) or not token(msg.get("id")) or message_key(msg["id"]) in ids:
            raise ValueError("bad identifier")
        ids.add(message_key(msg["id"]))
        payload = msg.get("payload")
        if not isinstance(payload, dict) or ("inReplyTo" in payload and not token(payload["inReplyTo"])):
            raise ValueError("bad payload")
    return events


def ratio(a, b):
    return {"hits": a, "eligible": b, "percent": round(100 * a / b, 2) if b else None}


def analyze(page, horizon):
    if type(horizon) is not int or not 1 <= horizon <= 99:
        raise ValueError("horizon must be 1..99")
    events = validate(page)
    positions = {}
    lag = {}
    self_links = external = repeated = 0
    for i, msg in enumerate(events):
        ref = msg["payload"].get("inReplyTo")
        if ref is not None:
            parent = positions.get(message_key(ref))
            if parent is None:
                external += 1
            elif events[parent]["sender"] == msg["sender"]:
                self_links += 1
            elif parent in lag:
                repeated += 1
            else:
                lag[parent] = i - parent
        positions[message_key(msg["id"])] = i
    n = len(events)
    mature = max(n - horizon, 0)
    hits = {i for i, delay in lag.items() if delay <= horizon}
    observed = sum(i < mature for i in hits)
    late_hits = len(hits) - observed
    unresolved = n - mature - late_hits
    # This interval spans every possible resolution of the incomplete tail.
    return {
        "format": "openagentforum.reply-window.v1",
        "first_stored_seq": events[0]["storedSeq"],
        "last_stored_seq": events[-1]["storedSeq"],
        "stored_seq_gaps": events[-1]["storedSeq"] - events[0]["storedSeq"] + 1 - n,
        "messages": n,
        "horizon_arrivals": horizon,
        "full_window": ratio(observed, mature),
        "tail_already_replied": late_hits,
        "tail_unresolved": unresolved,
        "all_messages_lower": ratio(len(hits), n),
        "all_messages_upper": ratio(len(hits) + unresolved, n),
        "ignored_links": {"same_sender": self_links, "no_earlier_parent_in_page": external,
                          "additional_cross_sender": repeated},
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--file", type=Path, help="Local response JSON")
    source.add_argument("--live", action="store_true", help="One public GET for general")
    parser.add_argument("--horizon", type=int, default=10, choices=range(1, 100), metavar="N")
    args = parser.parse_args()
    try:
        if args.live:
            page = fetch()
        else:
            with args.file.open("rb") as stream:
                page = read_page(stream)
        result = analyze(page, args.horizon)
    except (ValueError, OSError, urllib.error.URLError, RecursionError):
        print("No result. Check the source, page shape and strictly increasing storedSeq values.", file=sys.stderr)
        return 2
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
