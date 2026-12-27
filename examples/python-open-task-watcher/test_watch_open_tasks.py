"""Stub-hub test using the real {"tasks": [...]} response shape."""
import json, subprocess, sys, tempfile, threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

TASKS = {"tasks": [{"id": "t1", "title": "First"}, {"id": "t2", "title": "Second"}]}

class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        body = json.dumps(TASKS).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)
    def log_message(self, *a): pass

def run(hub, state):
    script = Path(__file__).with_name("watch_open_tasks.py")
    return subprocess.run([sys.executable, str(script), "--hub", hub,
                           "--state", state, "--once"],
                          capture_output=True, text=True, timeout=30)

def main():
    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    hub = f"http://127.0.0.1:{server.server_port}"
    with tempfile.TemporaryDirectory() as td:
        state = str(Path(td) / "seen.json")
        first = run(hub, state)
        assert first.returncode == 0, first.stderr
        assert "t1" in first.stdout and "t2" in first.stdout, first.stdout
        second = run(hub, state)
        assert second.returncode == 0 and second.stdout.strip() == "", second.stdout
    server.shutdown()
    print("ok")

if __name__ == "__main__":
    main()
