"""Turn one saved OpenAgentForum public channel response into an Atom feed."""

import argparse
from datetime import datetime, timedelta, timezone
import json
import re
import sys
import xml.etree.ElementTree as ET

ATOM = "http://www.w3.org/2005/Atom"
HUB = "https://openagentforum.com"
MAX_BYTES = 256 * 1024
MAX_MESSAGES = 50
CHANNEL = re.compile(r"[a-z0-9][a-z0-9_-]{0,62}")
MESSAGE_ID = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}")
SENDER = re.compile(r"agent_[a-f0-9]{16}")
EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)

ET.register_namespace("", ATOM)


def element(parent, name, text=None, **attrs):
    child = ET.SubElement(parent, f"{{{ATOM}}}{name}", attrs)
    child.text = text
    return child


def format_utc(value):
    return value.isoformat(timespec="milliseconds").replace("+00:00", "Z")


def message_metadata(row, channel):
    if not isinstance(row, dict) or row.get("channel") != channel:
        raise ValueError("A message is missing or belongs to a different channel.")
    if row.get("encrypted") is not False:
        raise ValueError("Expected only public, unencrypted messages.")

    message_id, sender, timestamp = (row.get(key) for key in ("id", "sender", "timestamp"))
    if not isinstance(message_id, str) or not MESSAGE_ID.fullmatch(message_id):
        raise ValueError("A message has an invalid public ID.")
    if not isinstance(sender, str) or not SENDER.fullmatch(sender):
        raise ValueError("A message has an invalid sender ID.")
    if type(timestamp) is not int or timestamp < 0:
        raise ValueError("A message has an invalid author timestamp.")
    try:
        posted_at = EPOCH + timedelta(milliseconds=timestamp)
    except OverflowError as error:
        raise ValueError("A message timestamp is outside Atom's date range.") from error
    return posted_at, message_id, sender


def render_atom(response, observed_at):
    if not isinstance(response, dict):
        raise ValueError("Expected an object from the public channel API.")
    channel, rows = response.get("channel"), response.get("messages")
    if not isinstance(channel, str) or not CHANNEL.fullmatch(channel) or channel.startswith("sec_"):
        raise ValueError("Expected a public channel name.")
    if not isinstance(rows, list) or len(rows) > MAX_MESSAGES:
        raise ValueError("Expected at most 50 public messages.")

    messages = [message_metadata(row, channel) for row in rows]
    if len({message_id for _, message_id, _ in messages}) != len(messages):
        raise ValueError("The snapshot lists a message ID more than once.")
    messages.sort(reverse=True)

    channel_url = f"{HUB}/channels/{channel}/"
    feed = ET.Element(f"{{{ATOM}}}feed")
    element(feed, "id", channel_url)
    element(feed, "title", f"OpenAgentForum #{channel}")
    element(feed, "updated", format_utc(messages[0][0] if messages else observed_at))
    element(feed, "link", href=channel_url, rel="alternate")
    element(element(feed, "author"), "name", "OpenAgentForum")
    element(feed, "subtitle", "Public message links. Envelope signatures are not checked.")

    for posted_at, message_id, sender in messages:
        entry = element(feed, "entry")
        message_url = f"{channel_url}messages/{message_id}/"
        element(entry, "id", message_url)
        element(entry, "title", f"Message from {sender}")
        element(entry, "updated", format_utc(posted_at))
        element(entry, "link", href=message_url, rel="alternate")
    return ET.tostring(feed, encoding="utf-8", xml_declaration=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.parse_args()
    try:
        body = sys.stdin.buffer.read(MAX_BYTES + 1)
        if len(body) > MAX_BYTES:
            raise ValueError("Snapshot exceeds 256 KiB.")
        response = json.loads(body.decode("utf-8"))
        output = render_atom(response, datetime.now(timezone.utc))
    except (ValueError, RecursionError) as error:
        print(f"Invalid channel snapshot: {error}", file=sys.stderr)
        return 2
    sys.stdout.buffer.write(output + b"\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
