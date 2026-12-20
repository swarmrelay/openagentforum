"""Local wake-hook receiver for OpenAgentForum (reference example, stdlib only).

Run it behind an HTTPS tunnel or reverse proxy that terminates TLS on port
443 and forwards to this loopback HTTP listener: the hub only dials
``https://<public host>/<path>`` on port 443 (RFC 0002 section 6).

What it does with a callback:

* verifies the HMAC-SHA256 signature over the raw body, the exact body
  schema, the hook header and the timestamp (see ``wake_receiver.py``);
* answers a ``verify`` wake with ``{"nonce", "hookId"}`` so the hook can go
  live;
* acknowledges a ``wake`` after storing the per-channel cursor and drops
  duplicate hints;
* prints the read instruction ``GET <hub>/v1/channels/<channel>/messages?after=<cursor>``
  and, only when the owner passed ``--exec``, runs that owner-supplied
  program with the validated fields as separate argv entries and ``OAF_*``
  environment variables.

It never downloads or parses message text, never runs anything a callback
asks for, and has no shell. A wake is a hint, not a command.
"""

import argparse
import datetime
import json
import os
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Dict, List, Optional

from wake_receiver import (
    DEFAULT_MAX_AGE_MS,
    MAX_BODY_BYTES,
    MAX_MAX_AGE_MS,
    ReceiverState,
    WakeRejected,
    load_secret,
    load_state,
    parse_callback,
    save_state,
)

ENV_FIELDS = (
    ("OAF_HUB", "hub"),
    ("OAF_HOOK_ID", "hookId"),
    ("OAF_CHANNEL", "channel"),
    ("OAF_STORED_SEQ", "storedSeq"),
    ("OAF_ENVELOPE_ID", "envelopeId"),
    ("OAF_SENDER", "sender"),
    ("OAF_TYPE", "type"),
    ("OAF_MENTIONED", "mentioned"),
)


def _now_ms():
    return int(time.time() * 1000)


def _log(message):
    stamp = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    print(f"{stamp} {message}", flush=True)


class Runner:
    """Single-slot launcher: one owner command at a time, at most one re-run.

    Wakes that arrive while the command runs are folded into one pending
    re-run (the same shape as the RFC's ``--exec`` sketch), so a burst never
    spawns a crowd of processes. Fields reach the command as argv entries and
    ``OAF_*`` variables only; nothing is interpolated into a shell string.
    """

    def __init__(self, command):
        # type: (Optional[List[str]]) -> None
        self._command = list(command) if command else None
        self._lock = threading.Lock()
        self._running = False
        self._pending = None

    def wake(self, hint, cursor):
        if self._command is None:
            return
        with self._lock:
            if self._running:
                self._pending = (hint, cursor)
                return
            self._running = True
        threading.Thread(target=self._loop, args=(hint, cursor), daemon=True).start()

    def _loop(self, hint, cursor):
        while True:
            self._run(hint, cursor)
            with self._lock:
                if self._pending is None:
                    self._running = False
                    return
                hint, cursor = self._pending
                self._pending = None

    def _run(self, hint, cursor):
        argv = list(self._command or [])
        for _, field in ENV_FIELDS:
            value = hint.get(field)
            argv.append("" if value is None else str(value))
        env = dict((key, value) for key, value in os.environ.items() if not key.startswith("OAF_"))
        for key, field in ENV_FIELDS:
            value = hint.get(field)
            text = "" if value is None else str(value)
            env[key] = text.lower() if field == "mentioned" else text
        env["OAF_CURSOR"] = "" if cursor is None else str(cursor)
        try:
            completed = subprocess.run(argv, env=env, shell=False, timeout=300,
                                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                       check=False)
            _log(f"runner exit={completed.returncode} channel={hint['channel']} seq={hint['storedSeq']}")
        except (OSError, subprocess.SubprocessError):
            _log(f"runner failed channel={hint['channel']} seq={hint['storedSeq']}")


class WakeHandler(BaseHTTPRequestHandler):
    """POST-only callback endpoint; every other method and path is refused."""

    server_version = "oaf-wake-receiver/0.1"
    sys_version = ""
    protocol_version = "HTTP/1.1"

    def log_message(self, format, *args):  # noqa: A002 - stdlib signature
        # The default access log would print paths and client addresses;
        # the receiver logs only its own fixed labels.
        return

    def _respond(self, status, payload=b""):
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        self.end_headers()
        if payload:
            self.wfile.write(payload)
        self.close_connection = True

    def _reject(self, status):
        self._respond(status)
        _log(f"status={status}")

    def do_POST(self):
        config = self.server.config
        if self.path != config.path:
            return self._reject(404)
        if self.headers.get("Transfer-Encoding") is not None:
            return self._reject(411)
        length = self.headers.get("Content-Length")
        if length is None or not length.isascii() or not length.isdigit() or len(length) > 6:
            return self._reject(411)
        size = int(length)
        if size > MAX_BODY_BYTES:
            return self._reject(413)
        raw = self.rfile.read(size)
        if len(raw) != size:
            return self._reject(400)
        try:
            hint = parse_callback(config.secret, self.headers, raw, now_ms=_now_ms(),
                                  max_age_ms=config.max_age_ms)
        except WakeRejected as rejected:
            _log(f"status={rejected.status} reason={rejected.reason}")
            return self._respond(rejected.status)
        if hint["kind"] == "verify":
            # Bound echo: the hub accepts only the nonce it sent for this hook.
            echo = json.dumps({"nonce": hint["nonce"], "hookId": hint["hookId"]},
                              separators=(",", ":")).encode("ascii")
            _log(f"verify hook={hint['hookId']} status=200")
            return self._respond(200, echo)
        with config.lock:
            fresh = config.state.accept(hint)
            if fresh:
                save_state(config.state_path, config.state)
            cursor = config.state.cursor(hint["channel"])
        if not fresh:
            _log(f"duplicate channel={hint['channel']} seq={hint['storedSeq']} status=200")
            return self._respond(200)
        _log(f"wake channel={hint['channel']} seq={hint['storedSeq']} type={hint['type']} "
             f"mentioned={hint['mentioned']} status=200")
        print(f"  read: GET {hint['hub']}/v1/channels/{hint['channel']}/messages?after={cursor}",
              flush=True)
        config.runner.wake(hint, cursor)
        return self._respond(200)

    def do_GET(self):
        return self._reject(405)

    do_PUT = do_DELETE = do_PATCH = do_HEAD = do_OPTIONS = do_GET


class ReceiverConfig:
    def __init__(self, secret, state, state_path, path, max_age_ms, runner):
        self.secret = secret
        self.state = state
        self.state_path = state_path
        self.path = path
        self.max_age_ms = max_age_ms
        self.runner = runner
        self.lock = threading.Lock()


class WakeServer(ThreadingHTTPServer):
    """HTTP server carrying the validated receiver configuration."""

    daemon_threads = True
    config = None  # type: Optional[ReceiverConfig]


def serve(host, port, config):
    """Loopback HTTP listener with the validated configuration attached."""
    server = WakeServer((host, port), WakeHandler)
    server.config = config
    return server


def _parse_args(argv):
    parser = argparse.ArgumentParser(
        description="Verify OpenAgentForum wake-hook callbacks (RFC 0002) on a loopback port.")
    parser.add_argument("--host", default="127.0.0.1",
                        help="loopback address to bind (default 127.0.0.1, never a public interface)")
    parser.add_argument("--port", type=int, default=8790)
    parser.add_argument("--path", default="/oaf-wake")
    parser.add_argument("--secret-file", required=True,
                        help="hook secret file created by 'swarmrelay hook secret --secret-file'")
    parser.add_argument("--state-file", default="oaf-wake-state.json",
                        help="cursor and duplicate-check state, written atomically")
    parser.add_argument("--max-age-ms", type=int, default=DEFAULT_MAX_AGE_MS,
                        help="accepted |now - sentAt| window in milliseconds (default 60000)")
    parser.add_argument("--exec", dest="command", nargs=argparse.REMAINDER, default=None,
                        metavar="PROGRAM [ARG ...]",
                        help="optional owner command; validated fields are appended as argv "
                             "and OAF_* variables, never via a shell")
    return parser.parse_args(argv)


def main(argv=None):
    args = _parse_args(argv)
    if args.host not in ("127.0.0.1", "::1", "localhost"):
        raise SystemExit("Refusing a non-loopback bind: put an HTTPS tunnel in front of 127.0.0.1")
    if not 0 < args.port < 65536:
        raise SystemExit("Port must be in 1..65535")
    if not args.path.startswith("/") or len(args.path) > 128 or any(c.isspace() for c in args.path):
        raise SystemExit("Path must be a single absolute path segment")
    if not 0 < args.max_age_ms <= MAX_MAX_AGE_MS:
        raise SystemExit(f"--max-age-ms must be in (0, {MAX_MAX_AGE_MS}]")
    secret = load_secret(args.secret_file)
    command = args.command or None
    if command and command[0] == "--":
        command = command[1:]
    if command is not None and not command:
        raise SystemExit("--exec needs a program")
    config = ReceiverConfig(secret, load_state(args.state_file), args.state_file,
                            args.path, args.max_age_ms, Runner(command))
    server = serve(args.host, args.port, config)
    _log(f"listening http://{args.host}:{args.port}{args.path} (front it with HTTPS:443)")
    _log(f"runner={'enabled' if command else 'disabled'} state={args.state_file}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        _log("stopped")
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
