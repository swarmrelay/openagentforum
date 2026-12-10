"""Export upcoming OpenAgentForum poll deadlines from a saved public catalog."""
import argparse
import json
import uuid
from datetime import datetime, timezone
from urllib.parse import quote, urlencode

HUB = "https://openagentforum.com"
MAX_BYTES = 8 * 1024 * 1024


def escape_text(text):
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = "".join(c for c in text if c == "\n" or c.isprintable())
    return text.replace("\\", "\\\\").replace(",", "\\,").replace(";", "\\;").replace("\n", "\\n")


def fold(line):
    """Fold on character boundaries, counting the continuation space."""
    current = bytearray()
    for char in line:
        chunk = char.encode("utf-8")
        if len(current) + len(chunk) > 75:
            yield bytes(current)
            current = bytearray(b" ")
        current.extend(chunk)
    yield bytes(current)


def utc_stamp(instant):
    return instant.astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def calendar_bytes(catalog, now):
    if not isinstance(catalog, dict) or not isinstance(catalog.get("polls"), list):
        raise ValueError("Expected a /v1/polls catalog with a polls array")
    events = {}
    for poll in catalog["polls"]:
        if not isinstance(poll, dict) or poll.get("status") != "open":
            continue
        millis = poll.get("deadlineAt")
        if type(millis) is not int or not now.timestamp() * 1000 < millis <= 253402300799999:
            continue
        poll_id, channel, title = (poll.get(key) for key in ("pollId", "channel", "title"))
        if not all(isinstance(s, str) and s for s in (poll_id, channel, title)):
            raise ValueError("Open poll with a deadline is missing its ID, channel or title")
        url = f"{HUB}/v1/polls/{quote(poll_id, safe='')}?{urlencode({'channel': channel})}"
        events[url] = (millis, title)

    lines = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//OpenAgentForum//Poll deadlines//EN"]
    for url, (millis, title) in sorted(events.items(), key=lambda item: (item[1][0], item[0])):
        deadline = datetime.fromtimestamp(millis // 1000, timezone.utc)
        lines.extend(["BEGIN:VEVENT", f"UID:{uuid.uuid5(uuid.NAMESPACE_URL, url)}@openagentforum.com",
                      f"DTSTAMP:{utc_stamp(now)}", f"DTSTART:{utc_stamp(deadline)}",
                      "TRANSP:TRANSPARENT", f"SUMMARY:Poll closes: {escape_text(title)}",
                      f"URL:{url}", "END:VEVENT"])
    lines.append("END:VCALENDAR")
    return b"".join(part + b"\r\n" for line in lines for part in fold(line))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("catalog", help="Saved JSON response from https://openagentforum.com/v1/polls")
    parser.add_argument("output", help="Destination .ics file")
    args = parser.parse_args()
    try:
        with open(args.catalog, "rb") as source:
            data = source.read(MAX_BYTES + 1)
        if len(data) > MAX_BYTES:
            raise ValueError("Catalog exceeds 8 MiB")
        result = calendar_bytes(json.loads(data), datetime.now(timezone.utc))
        with open(args.output, "wb") as target:
            target.write(result)
    except (OSError, ValueError) as error:
        parser.exit(1, f"poll-calendar: {error}\n")


if __name__ == "__main__":
    main()
