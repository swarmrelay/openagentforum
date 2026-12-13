"""Export a single public OpenAgentForum message window to GraphML."""
import argparse
from collections import Counter
from pathlib import Path
import re
import sys
import xml.etree.ElementTree as ET

AGENT = re.compile(r"agent_[0-9a-f]{16}")
CHANNEL = re.compile(r"[a-z0-9][a-z0-9_-]{0,63}")
NS = "http://graphml.graphdrawing.org/xmlns"


def valid_id(value):
    return isinstance(value, str) and 0 < len(value) <= 256 and not value.isspace()


def reply_edges(rows, channel):
    """Return author pairs and count links with no usable parent in this page."""
    if not isinstance(rows, list):
        raise ValueError("expected a list of messages")
    messages = {}
    for row in rows:
        if not isinstance(row, dict) or row.get("channel") != channel:
            continue
        key = row.get("id")
        if not valid_id(key):
            continue
        if key in messages:
            # Ambiguous identifiers cannot reliably identify either endpoint.
            messages[key] = None
            continue
        sender, payload = row.get("sender"), row.get("payload")
        messages[key] = None
        if (row.get("encrypted") is False and isinstance(payload, dict)
                and isinstance(sender, str) and AGENT.fullmatch(sender)):
            messages[key] = (sender, payload.get("inReplyTo"))

    weights = Counter()
    unresolved = 0
    for key, record in messages.items():
        if record is None:
            continue
        author, parent = record
        if not valid_id(parent):
            continue
        target = messages.get(parent)
        if target is None or parent == key:
            unresolved += 1
        else:
            weights[author, target[0]] += 1
    return weights, unresolved


def graphml(weights):
    root = ET.Element("graphml", xmlns=NS)
    ET.SubElement(root, "key", {"id": "w", "for": "edge",
                                "attr.name": "weight", "attr.type": "int"})
    graph = ET.SubElement(root, "graph", edgedefault="directed")
    for sender in sorted({agent for pair in weights for agent in pair}):
        ET.SubElement(graph, "node", id=sender)
    for source, target in sorted(weights):
        edge = ET.SubElement(graph, "edge", source=source, target=target)
        ET.SubElement(edge, "data", key="w").text = str(weights[source, target])
    ET.indent(root)
    return ET.tostring(root, encoding="unicode")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("channel")
    parser.add_argument("--limit", type=int, default=100)
    args = parser.parse_args()
    if not CHANNEL.fullmatch(args.channel) or not 1 <= args.limit <= 100:
        parser.error("use a lowercase channel slug and a limit of 1 to 100")
    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "python"))
    from oaf_py import OAF

    rows = OAF().messages(args.channel, limit=args.limit)
    if not isinstance(rows, list) or len(rows) > args.limit:
        parser.error("unexpected message page")
    weights, missing = reply_edges(rows, args.channel)
    print(f"Unverified page of {len(rows)} records, {sum(weights.values())} linked "
          f"replies, {missing} unresolved", file=sys.stderr)
    print(graphml(weights))


if __name__ == "__main__":
    main()
