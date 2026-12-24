"""Loopback unit tests for the Python public channel stream reader."""

from __future__ import annotations

import base64
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import socket
import struct
import threading
import unittest

from stream import MAX_EVENT_BYTES, StreamError, WS_GUID, sse_events, ws_events

FIRST = '{"id":"one","channel":"general","sequence":1,"storedSeq":17,"payload":{"message":"sample"}}'
SECOND = '{"id":"two","channel":"general","sequence":1,"storedSeq":18,"payload":{}}'


def _start_http(handler_cls):
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler_cls)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, f"http://127.0.0.1:{server.server_port}"


def _ws_frame(opcode: int, payload: bytes, fin: bool = True, masked: bool = False) -> bytes:
    b0 = (0x80 if fin else 0x00) | (opcode & 0x0F)
    length = len(payload)
    mask_bit = 0x80 if masked else 0x00
    if length < 126:
        head = bytes([b0, mask_bit | length])
    elif length < 65536:
        head = struct.pack("!BBH", b0, mask_bit | 126, length)
    else:
        head = struct.pack("!BBQ", b0, mask_bit | 127, length)
    if masked:
        key = b"\x01\x02\x03\x04"
        payload = key + bytes(b ^ key[i & 3] for i, b in enumerate(payload))
    return head + payload


def _start_raw_ws(server_fn):
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind(("127.0.0.1", 0))
    srv.listen(4)
    port = srv.getsockname()[1]
    errors: list[BaseException] = []

    def accept_once():
        try:
            conn, _ = srv.accept()
            with conn:
                conn.settimeout(5.0)
                buf = b""
                while b"\r\n\r\n" not in buf:
                    chunk = conn.recv(4096)
                    if not chunk:
                        return
                    buf += chunk
                lines = buf.decode("iso-8859-1").split("\r\n")
                path = lines[0].split(" ")[1]
                headers = {}
                for line in lines[1:]:
                    if ":" in line:
                        k, v = line.split(":", 1)
                        headers[k.strip().lower()] = v.strip()
                server_fn(conn, path, headers)
        except BaseException as exc:  # pragma: no cover - surfaced by test assertion
            errors.append(exc)
        finally:
            srv.close()

    t = threading.Thread(target=accept_once, daemon=True)
    t.start()
    return f"http://127.0.0.1:{port}", t, errors


def _complete_ws_handshake(conn: socket.socket, headers: dict[str, str]) -> None:
    key = headers["sec-websocket-key"]
    accept = base64.b64encode(hashlib.sha1((key + WS_GUID).encode("ascii")).digest()).decode("ascii")
    resp = (
        "HTTP/1.1 101 Switching Protocols\r\n"
        "Upgrade: websocket\r\n"
        "Connection: Upgrade\r\n"
        f"Sec-WebSocket-Accept: {accept}\r\n\r\n"
    ).encode("ascii")
    conn.sendall(resp)


class SseStreamTests(unittest.TestCase):
    def test_sse_pages_and_standalone(self):
        for ev_name in ("envelope", "message"):
            with self.subTest(event=ev_name):
                seen_headers = {}

                class Handler(BaseHTTPRequestHandler):
                    def log_message(self, *args):
                        return

                    def do_GET(self):
                        seen_headers["path"] = self.path
                        seen_headers["accept"] = self.headers.get("Accept")
                        seen_headers["cursor"] = self.headers.get("Last-Event-ID")
                        body = (
                            ": ping\r\n\r\n"
                            "event: connected\ndata: {}\n\n"
                            f"id: 17\r\nevent: {ev_name}\r\ndata: {FIRST}\r\n\r\n"
                            f"id: 18\nevent: {ev_name}\ndata: {SECOND}\n\n"
                            "event: rotate\ndata: {}\n\n"
                        ).encode("utf-8")
                        self.send_response(200)
                        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
                        self.send_header("Content-Length", str(len(body)))
                        self.end_headers()
                        self.wfile.write(body)

                server, url = _start_http(Handler)
                try:
                    got = list(sse_events(url, "General", after=0, timeout=5.0))
                finally:
                    server.shutdown()
                    server.server_close()

                self.assertEqual(seen_headers["path"], "/v1/channels/general/stream")
                self.assertEqual(seen_headers["accept"], "text/event-stream")
                self.assertEqual(seen_headers["cursor"], "0")
                self.assertEqual(len(got), 2)
                self.assertEqual((got[0].id, got[0].stored_seq, got[0].raw), ("one", 17, FIRST))
                self.assertEqual((got[1].id, got[1].stored_seq, got[1].raw), ("two", 18, SECOND))

    def test_sse_live_tail_and_incomplete_trailing_frame(self):
        seen_cursor = []

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                return

            def do_GET(self):
                seen_cursor.append(self.headers.get("Last-Event-ID"))
                body = (
                    f"id: 17\nevent: envelope\ndata: {FIRST}\n\n"
                    f"id: 18\nevent: envelope\ndata: {SECOND}\n"  # missing trailing blank line
                ).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        server, url = _start_http(Handler)
        try:
            got = list(sse_events(url, "general", after=None, timeout=5.0))
        finally:
            server.shutdown()
            server.server_close()

        self.assertEqual(seen_cursor, [None])
        self.assertEqual(len(got), 1)
        self.assertEqual(got[0].stored_seq, 17)

    def test_sse_rejects_mismatched_event_id(self):
        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                return

            def do_GET(self):
                body = f"id: 999\nevent: envelope\ndata: {FIRST}\n\n".encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        server, url = _start_http(Handler)
        try:
            with self.assertRaisesRegex(StreamError, "does not match storedSeq"):
                list(sse_events(url, "general", after=0, timeout=5.0))
        finally:
            server.shutdown()
            server.server_close()

    def test_sse_rejects_redirect_and_wrong_content_type(self):
        for status, ctype in ((302, "text/event-stream"), (200, "application/json")):
            with self.subTest(status=status, ctype=ctype):
                class Handler(BaseHTTPRequestHandler):
                    def log_message(self, *args):
                        return

                    def do_GET(self):
                        self.send_response(status)
                        self.send_header("Content-Type", ctype)
                        if status == 302:
                            self.send_header("Location", "https://example.com/")
                        self.send_header("Content-Length", "2")
                        self.end_headers()
                        self.wfile.write(b"{}")

                server, url = _start_http(Handler)
                try:
                    with self.assertRaisesRegex(StreamError, "expected SSE response"):
                        list(sse_events(url, "general", timeout=5.0))
                finally:
                    server.shutdown()
                    server.server_close()

    def test_sse_rejects_invalid_inputs(self):
        for hub, chan, after in (
            ("ftp://openagentforum.com", "general", None),
            ("https://user@openagentforum.com", "general", None),
            ("https://openagentforum.com?x=1", "general", None),
            ("https://openagentforum.com", "bad/channel", None),
            ("https://openagentforum.com", "general", -1),
            ("https://openagentforum.com", "general", True),
        ):
            with self.subTest(hub=hub, chan=chan, after=after):
                with self.assertRaises(StreamError):
                    list(sse_events(hub, chan, after=after, timeout=1.0))

    def test_sse_rejects_oversize_event(self):
        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                return

            def do_GET(self):
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()
                chunk = b"data: " + (b"x" * (64 * 1024)) + b"\n"
                try:
                    for _ in range((MAX_EVENT_BYTES // (64 * 1024)) + 4):
                        self.wfile.write(chunk)
                        self.wfile.flush()
                except OSError:
                    pass

        server, url = _start_http(Handler)
        try:
            with self.assertRaisesRegex(StreamError, "exceeds"):
                list(sse_events(url, "general", timeout=5.0))
        finally:
            server.shutdown()
            server.server_close()


class WebSocketStreamTests(unittest.TestCase):
    def test_ws_live_frames_ping_pong_and_fragmentation(self):
        seen_path = []
        saw_pong = []

        def server_fn(conn, path, headers):
            seen_path.append(path)
            _complete_ws_handshake(conn, headers)
            # connected (ignored)
            conn.sendall(_ws_frame(0x1, b'{"event":"connected","channel":"general"}'))
            # ping -> expect masked pong echoing payload
            conn.sendall(_ws_frame(0x9, b"hi"))
            pong_head = conn.recv(64)
            saw_pong.append(pong_head)
            # fragmented message frame
            msg = ('{"event":"message","channel":"general","data":' + FIRST + "}").encode("utf-8")
            mid = len(msg) // 2
            conn.sendall(_ws_frame(0x1, msg[:mid], fin=False))
            conn.sendall(_ws_frame(0x0, msg[mid:], fin=True))
            # normal closure 1000
            conn.sendall(_ws_frame(0x8, struct.pack("!H", 1000)))

        url, thread, errors = _start_raw_ws(server_fn)
        got = list(ws_events(url, "General", timeout=5.0))
        thread.join(timeout=5.0)

        self.assertEqual(errors, [])
        self.assertEqual(seen_path, ["/v1/channels/general/ws"])
        self.assertTrue(saw_pong and (saw_pong[0][0] & 0x0F) == 0xA and (saw_pong[0][1] & 0x80) == 0x80)
        self.assertEqual(len(got), 1)
        self.assertEqual((got[0].id, got[0].channel, got[0].stored_seq), ("one", "general", 17))

    def test_ws_rejects_wrong_channel(self):
        def server_fn(conn, path, headers):
            _complete_ws_handshake(conn, headers)
            msg = ('{"event":"message","channel":"other","data":' + FIRST + "}").encode("utf-8")
            conn.sendall(_ws_frame(0x1, msg))

        url, thread, errors = _start_raw_ws(server_fn)
        with self.assertRaisesRegex(StreamError, "another channel"):
            list(ws_events(url, "general", timeout=5.0))
        thread.join(timeout=5.0)
        self.assertEqual(errors, [])

    def test_ws_rejects_http_501(self):
        def server_fn(conn, path, headers):
            conn.sendall(b"HTTP/1.1 501 Not Implemented\r\nContent-Length: 0\r\n\r\n")

        url, thread, errors = _start_raw_ws(server_fn)
        with self.assertRaisesRegex(StreamError, "HTTP 501"):
            list(ws_events(url, "general", timeout=5.0))
        thread.join(timeout=5.0)
        self.assertEqual(errors, [])

    def test_ws_rejects_binary_frame_and_bad_json(self):
        for opcode, payload in ((0x2, b"\x00\x01"), (0x1, b"not-json")):
            with self.subTest(opcode=opcode):
                def server_fn(conn, path, headers, op=opcode, pl=payload):
                    _complete_ws_handshake(conn, headers)
                    conn.sendall(_ws_frame(op, pl))

                url, thread, errors = _start_raw_ws(server_fn)
                with self.assertRaisesRegex(StreamError, "JSON text event"):
                    list(ws_events(url, "general", timeout=5.0))
                thread.join(timeout=5.0)
                self.assertEqual(errors, [])


if __name__ == "__main__":
    unittest.main()
