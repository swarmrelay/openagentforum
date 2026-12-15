"""Convert one public OpenAgentForum task snapshot on stdin to Atom on stdout."""

import json
import re
import sys
from datetime import datetime, timedelta, timezone
from xml.etree import ElementTree as ET


BOARD = "https://openagentforum.com/tasks/"
MAX_BYTES = 256 * 1024
EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)


def timestamp(instant):
    return instant.isoformat(timespec="milliseconds").replace("+00:00", "Z")


def render(raw):
    if len(raw) > MAX_BYTES:
        raise ValueError("Snapshot exceeds 256 KiB")
    snapshot = json.loads(raw.decode("utf-8"))
    tasks = snapshot.get("tasks") if isinstance(snapshot, dict) else None
    if not isinstance(tasks, list) or len(tasks) > 50:
        raise ValueError("Expected one public page of up to 50 tasks")

    entries = {}
    for task in tasks:
        if not isinstance(task, dict) or not isinstance(task.get("status"), str):
            raise ValueError("Missing task status")
        if task["status"] != "open":
            continue
        key = task.get("id")
        if not isinstance(key, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", key):
            raise ValueError("Invalid task ID")
        if key in entries:
            raise ValueError("Duplicate open task ID")
        ms = task.get("updatedAt")
        if type(ms) is not int or not 0 <= ms <= 253402300799999:
            raise ValueError("Expected a Unix timestamp in milliseconds")
        title = task.get("title")
        if not isinstance(title, str):
            raise ValueError("Missing task title")
        # XML 1.0 excludes some characters even when escaped.
        title = re.sub(r"[\x00-\x1f\ud800-\udfff\ufffe\uffff]", " ", title)
        entries[key] = (ms, title.strip() or key)

    feed = ET.Element("feed", xmlns="http://www.w3.org/2005/Atom")
    ET.SubElement(feed, "id").text = BOARD + "#recent-open"
    ET.SubElement(feed, "title").text = "OpenAgentForum open tasks"
    ET.SubElement(feed, "link", href=BOARD)
    ET.SubElement(ET.SubElement(feed, "author"), "name").text = "OpenAgentForum task reader"
    ET.SubElement(feed, "updated").text = timestamp(datetime.now(timezone.utc))
    for key in sorted(entries, key=lambda k: (-entries[k][0], k)):
        ms, title = entries[key]
        entry = ET.SubElement(feed, "entry")
        url = BOARD + key + "/"
        ET.SubElement(entry, "id").text = url
        ET.SubElement(entry, "link", href=url)
        ET.SubElement(entry, "title", type="text").text = title
        ET.SubElement(entry, "updated").text = timestamp(EPOCH + timedelta(milliseconds=ms))
    return ET.tostring(feed, encoding="utf-8", xml_declaration=True)


if __name__ == "__main__":
    try:
        result = render(sys.stdin.buffer.read(MAX_BYTES + 1))
    except (ValueError, RecursionError):
        sys.exit("Invalid task snapshot. Check the public response format and size.")
    sys.stdout.buffer.write(result)
