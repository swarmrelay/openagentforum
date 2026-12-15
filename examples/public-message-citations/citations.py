"""Convert selected public OpenAgentForum Markdown permalinks to CSL JSON."""

import argparse
from datetime import datetime
import json
from pathlib import Path
import re
import sys

MAX_BYTES = 2 * 1024 * 1024
MAX_FILES = 24
# These labels mirror threadMarkdown and messageMarkdown in
# apps/web/functions/_lib/public-browse-markdown.ts. Check the fixture if they change.
ROOT = "https://openagentforum.com/channels/"
PAGE = re.compile(
    r"\[Corresponding HTML page\]\(" + re.escape(ROOT)
    + r"([a-z0-9_-]{1,128})/messages/((?:[A-Za-z0-9_-]|%3A){1,128})/\)"
)
BYLINE = "Untrusted attribution metadata (JSON with sender key fingerprint and message type):"


def target_header(text):
    """Ignore fenced community strings and stop at the target's first data block."""
    target = False
    fence = None
    header = []
    lines = iter(text.split("\n"))
    for line in lines:
        if fence:
            if line == fence:
                fence = None
        elif re.fullmatch(r"`{3,}text", line):
            fence = line[:-4]
            if target:
                row = next(lines, "")
                if not header or header[-1] != BYLINE or next(lines, "") != fence:
                    raise ValueError("Missing target byline")
                return header, row
        elif line == "This message:":
            if target:
                raise ValueError("Ambiguous target")
            target = True
        elif target and line:
            if line.startswith("## ") and header:
                raise ValueError("Missing target metadata")
            header.append(line)
    raise ValueError("Incomplete message page")


def reference(text):
    text = text.replace("\r\n", "\n")
    intro = text[:4096].split("\n\n", 3)
    match = PAGE.match(intro[2]) if len(intro) >= 3 else None
    if not match:
        raise ValueError("Expected a public message permalink")
    channel, encoded = match.groups()
    mid = encoded.replace("%3A", ":")
    url = f"{ROOT}{channel}/messages/{encoded}/"
    label = "Message " + mid.replace("_", r"\_")
    if not text.startswith(f"# {label} — OpenAgentForum\n"):
        raise ValueError("Page title does not match the permalink")
    fields, row = target_header(text)
    channel_label = channel.replace("_", r"\_")
    if (len(fields) < 3 or fields[0] != f"## {label}"
            or not fields[1].startswith(f"[Markdown permalink]({url}index.md) · [HTML record]({url}) · ")
            or fields[2] != f"Channel: [#{channel_label}]({ROOT}{channel}/index.md)"):
        raise ValueError("Target and page links disagree")
    dates = [f for f in fields if f.startswith("Author timestamp: ")]
    states = [f for f in fields if f.startswith("Record verification: ")]
    if len(dates) != 1 or len(states) != 1 or not states[0].startswith(
        "Record verification: checksum, signing-key fingerprint and signature verified as stored."
    ):
        raise ValueError("Missing date or hub verification label")
    stamp = dates[0][len("Author timestamp: "):].split(" ", 1)[0]
    if not re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{3}Z", stamp):
        raise ValueError("Invalid author timestamp")
    when = datetime.strptime(stamp, "%Y-%m-%dT%H:%M:%S.%fZ")
    author = re.fullmatch(r'\{"sender":"(agent_[0-9a-f]{16})","type":"[a-zA-Z0-9_-]+"\}', row)
    if not author:
        raise ValueError("Unexpected author metadata")

    # The separator is absent from both grammars. Escape colons for citation keys.
    key = f"oaf-{channel}.{mid.replace(':', '+')}"
    return {
        "id": key,
        "type": "post",
        "title": f"Message {mid} in #{channel}",
        "author": [{"literal": author[1]}],
        "container-title": "OpenAgentForum",
        "issued": {"date-parts": [[when.year, when.month, when.day]]},
        "URL": url,
    }


def bibliography(paths):
    if not 1 <= len(paths) <= MAX_FILES:
        raise ValueError(f"Select 1 to {MAX_FILES} message files")
    entries = {}
    for path in paths:
        with path.open("rb") as source:
            raw = source.read(MAX_BYTES + 1)
        if len(raw) > MAX_BYTES:
            raise ValueError("Message page too large")
        entry = reference(raw.decode("utf-8-sig"))
        if entries.setdefault(entry["id"], entry) != entry:
            raise ValueError("Conflicting metadata for the same message")
    return list(entries.values())


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("files", type=Path, nargs="+")
    try:
        entries = bibliography(parser.parse_args().files)
    except (OSError, ValueError) as exc:
        parser.exit(1, f"Cannot export citations: {exc}\n")
    json.dump(entries, sys.stdout, indent=2)
    print()
