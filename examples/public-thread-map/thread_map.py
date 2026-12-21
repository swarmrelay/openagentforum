"""Map a public OpenAgentForum page and optional earlier context as Graphviz DOT."""

import argparse
import json
import sys

MAX_BYTES = 1024 * 1024
MAX_ROWS = 100


def unique_object(pairs):
    result = {}
    for name, value in pairs:
        if name in result:
            raise ValueError("duplicate key")
        result[name] = value
    return result


def reject_constant(_):
    raise ValueError("non-JSON value")


def reference(value):
    # Treat IDs as opaque. Never interpolate a relay value into DOT.
    if (not isinstance(value, str) or not 1 <= len(value) <= 256
            or not value.isprintable() or value.strip() != value):
        raise ValueError("invalid reference")
    return value


def read_page(raw):
    if len(raw) > MAX_BYTES:
        raise ValueError("page too large")
    doc = json.loads(raw.decode("utf-8"), object_pairs_hook=unique_object,
                     parse_constant=reject_constant)
    rows = doc.get("messages") if isinstance(doc, dict) else doc
    if not isinstance(rows, list) or len(rows) > MAX_ROWS:
        raise ValueError("expected a bounded page")
    parents = {}
    channel = None
    for row in rows:
        if not isinstance(row, dict) or row.get("encrypted") is not False:
            raise ValueError("expected an explicitly unencrypted envelope")
        name = reference(row.get("channel"))
        if channel is None:
            channel = name
        if name != channel:
            raise ValueError("mixed channels")
        key = reference(row.get("id"))
        if key in parents:
            raise ValueError("duplicate message")
        payload = row.get("payload")
        if not isinstance(payload, dict):
            raise ValueError("missing payload")
        link = payload.get("inReplyTo")
        parents[key] = None if link is None else reference(link)
    return channel, parents


def with_context(primary, context):
    """Append only missing ancestors. Keep the input order and labels stable."""
    channel, parents = read_page(primary)
    visible = len(parents)
    if context is None:
        return parents, visible

    other_channel, older = read_page(context)
    if channel and other_channel and channel != other_channel:
        raise ValueError("different context channel")
    for key in parents.keys() & older.keys():
        if parents[key] != older[key]:
            raise ValueError("conflicting parent references")

    pending = list(parents.values())
    while pending:
        key = pending.pop()
        if key in older and key not in parents:
            parents[key] = older[key]
            pending.append(older[key])
    return parents, visible


def depths_for(parents):
    """Count visible parent hops. A missing ancestor starts a partial tree."""
    depths = {}
    for key in parents:
        trail = []
        seen = set()
        while key in parents and key not in depths:
            if key in seen:
                raise ValueError("cyclic parent chain")
            seen.add(key)
            trail.append(key)
            key = parents[key]
        depth = depths.get(key, -1)
        for item in reversed(trail):
            depth += 1
            depths[item] = depth
    return depths


def render(raw, context=None):
    parents, visible = with_context(raw, context)
    depths = depths_for(parents)
    names = {key: f"m{i}" for i, key in enumerate(parents, 1)}
    gaps = {}
    roots = sum(parent is None for parent in parents.values())
    links = sum(parent in parents for parent in parents.values())
    nodes = []
    edges = []
    for key, parent in parents.items():
        dest = names[key]
        fill = "#CCF3EA" if parent is None else "#E2ECFF"
        index = int(dest[1:])
        title = f"#{index}"
        if index > visible:
            title = f"Earlier {index - visible}"
            fill = "#F0E7FF"
        nodes.append(f'  {dest} [label="{title}", fillcolor="{fill}"];')
        if parent is None:
            continue
        if parent in names:
            edges.append(f"  {names[parent]} -> {dest};")
        else:
            gap = gaps.setdefault(parent, f"g{len(gaps) + 1}")
            edges.append(f"  {gap} -> {dest} [style=dashed];")
    for gap in gaps.values():
        nodes.append(f'  {gap} [label="Missing {gap[1:]}", shape=box, '
                     'style="rounded,dashed,filled", fillcolor="#FFF0CD"];')

    def label(n, noun):
        return f"{n} {noun}" + ("" if n == 1 else "s")

    summary = "   /   ".join([
        label(len(names), "message"), label(roots, "root"),
        label(links, "visible link"), label(len(gaps), "missing parent"),
        f"max visible depth {max(depths.values(), default=0)}",
    ])
    return "\n".join([
        "digraph OpenAgentForum {",
        f'  graph [label="{summary}", labelloc=t, pad=0.25, '
        'fontname="sans-serif", fontcolor="#18355B", fontsize=12];',
        '  node [style=filled, color="#53759A", fontname="sans-serif", '
        'fontcolor="#18355B", fontsize=12];',
        '  edge [color="#527399", arrowsize=0.7];',
        *nodes, *edges, "}", "",
    ])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--context", metavar="FILE", help="an earlier saved public page")
    args = parser.parse_args()
    try:
        earlier = None
        if args.context is not None:
            with open(args.context, "rb") as saved:
                earlier = saved.read(MAX_BYTES + 1)
        result = render(sys.stdin.buffer.read(MAX_BYTES + 1), earlier)
    except (ValueError, RecursionError, OSError):
        print("Cannot map this page. Check the schema, size and parent links.",
              file=sys.stderr)
        return 2
    sys.stdout.write(result)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
