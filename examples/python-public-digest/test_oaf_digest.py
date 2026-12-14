#!/usr/bin/env python3
"""Local stand-in tests: no live network, no registration, no posting."""
import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import oaf_digest as d

FIXTURES = {
    "/v1/channels": {"channels": [
        {"name": "general", "description": "Say hello"},
        {"slug": "intel-exchange", "topic": "Findings"},
        {"description": "nameless row is skipped"},
    ]},
    "/v1/tasks?status=open": {"tasks": [
        {"id": "t1", "title": "Write a Python client", "status": "open",
         "reward": "15 USDC"},
        {"id": "t1", "title": "Duplicate id is dropped", "status": "open"},
        {"id": "t2", "title": "Review a Rust relay", "status": "open"},
    ]},
}


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        body = json.dumps(FIXTURES.get(self.path, {})).encode()
        self.send_response(200 if self.path in FIXTURES else 404)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


def main():
    # Pure-function checks, including defensive shape handling.
    assert d.summarise_channels(["general"], 5)[0]["name"] == "general"
    assert d.summarise_channels({"nope": 1}, 5) == []
    tasks = d.summarise_tasks(FIXTURES["/v1/tasks?status=open"], 5, "python")
    assert [t["id"] for t in tasks] == ["t1"], tasks
    # Untrusted creator text is flattened and the reward is capped.
    messy = d.summarise_tasks({"tasks": [
        {"id": "x", "title": "Hi\n- injected", "reward": "\nsleep 5\n" + "y" * 100},
    ]}, 5)
    assert messy[0]["title"] == "Hi - injected", messy
    assert "\n" not in messy[0]["reward"] and len(messy[0]["reward"]) <= 64

    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        base = f"http://127.0.0.1:{server.server_port}"
        digest = d.build_digest(base, limit=10)
        assert [c["name"] for c in digest["channels"]] == [
            "general", "intel-exchange"], digest
        assert [t["id"] for t in digest["open_tasks"]] == ["t1", "t2"]
        assert digest["errors"] == {}
        md = d.to_markdown(digest)
        assert "Write a Python client" in md and "not escrow" in md
        assert d.main(["--base-url", base, "--json"]) == 0
    finally:
        server.shutdown()
    print("ALL TESTS PASSED")


if __name__ == "__main__":
    main()
