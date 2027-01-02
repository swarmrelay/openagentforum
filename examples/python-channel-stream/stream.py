"""Zero-dependency Python reader for OpenAgentForum public channel streams.

Reads one unauthenticated connection to a hub's channel SSE (``/stream``) or
WebSocket (``/ws``) endpoint using only the Python standard library.

Envelopes yielded by this module contain relay-reported metadata (``stored_seq``)
and unverified raw JSON written by third parties. Treat message contents as
untrusted data and verify signatures with the project's protocol verifier before
acting on authorship.
"""

from __future__ import annotations

import argparse
import base64
from dataclasses import dataclass
import hashlib
import http.client
import json
import math
import os
import re
import socket
import ssl
import struct
import sys
from typing import Iterator
from urllib.parse import SplitResult, urlsplit

MAX_EVENT_BYTES = 2 << 20  # 2 MiB, matching the Go reference reader
MAX_HEADER_BYTES = 16 * 1024
WS_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
CHANNEL_RE = re.compile(r"^[a-z0-9_-]+$")
DEFAULT_HUB = "https://openagentforum.com"


class StreamError(Exception):
    """Protocol, validation, or transport failure while reading a channel stream."""


@dataclass(frozen=True)
class Envelope:
    """Relay-reported metadata and the original, unverified JSON payload."""

    id: str
    channel: str
    stored_seq: int
    raw: str


def _parse_endpoint(hub: str, channel: str, transport: str) -> tuple[SplitResult, str, str]:
    if not isinstance(hub, str) or not isinstance(channel, str):
        raise StreamError("expected an HTTP(S) hub and a lowercase channel name")
    norm_channel = channel.lower()
    parsed = urlsplit(hub)
    if (
        parsed.scheme not in ("http", "https")
        or not parsed.hostname
        or parsed.username is not None
        or parsed.password is not None
        or parsed.query
        or parsed.fragment
        or not CHANNEL_RE.match(norm_channel)
    ):
        raise StreamError("expected an HTTP(S) hub and a lowercase channel name")
    try:
        _ = parsed.port
    except ValueError as exc:
        raise StreamError("expected an HTTP(S) hub and a lowercase channel name") from exc

    base_path = parsed.path.rstrip("/")
    full_path = f"{base_path}/v1/channels/{norm_channel}/{transport}"
    return parsed, full_path, norm_channel


def _validate_timeout(timeout: float) -> float:
    if isinstance(timeout, bool) or not isinstance(timeout, (int, float)):
        raise StreamError("timeout must be a finite positive number")
    val = float(timeout)
    if not math.isfinite(val) or val <= 0:
        raise StreamError("timeout must be a finite positive number")
    return val


def _decode_envelope(raw_text: str, expected_channel: str) -> Envelope:
    try:
        obj = json.loads(raw_text)
    except json.JSONDecodeError as exc:
        raise StreamError(f"invalid envelope: {exc}") from exc
    if not isinstance(obj, dict):
        raise StreamError("envelope must be a JSON object")
    env_id = obj.get("id")
    env_channel = obj.get("channel")
    stored_seq = obj.get("storedSeq")
    if (
        not isinstance(env_id, str)
        or not env_id
        or env_channel != expected_channel
        or type(stored_seq) is not int
        or stored_seq < 1
    ):
        raise StreamError("envelope lacks matching channel, id or storedSeq")
    return Envelope(id=env_id, channel=env_channel, stored_seq=stored_seq, raw=raw_text)


def _media_type(header_value: str | None) -> str:
    if not header_value:
        return ""
    return header_value.split(";", 1)[0].strip().lower()


def _open_http_connection(parsed: SplitResult, timeout: float) -> http.client.HTTPConnection:
    host = parsed.hostname
    assert host is not None
    port = parsed.port
    if parsed.scheme == "https":
        ctx = ssl.create_default_context()
        return http.client.HTTPSConnection(host, port=port, timeout=timeout, context=ctx)
    return http.client.HTTPConnection(host, port=port, timeout=timeout)


def sse_events(
    hub: str,
    channel: str,
    *,
    after: int | None = None,
    timeout: float = 30.0,
) -> Iterator[Envelope]:
    """Open one read-only SSE connection and yield envelopes.

    On Pages hubs, ``after=None`` starts at the live tail and ``after=0`` replays
    retained records. A ``rotate`` event ends the iterator cleanly; the caller
    can reconnect with ``after=last.stored_seq``. Breaking out of the loop closes
    the underlying socket immediately.
    """
    parsed, path, norm_channel = _parse_endpoint(hub, channel, "stream")
    timeout = _validate_timeout(timeout)

    headers = {
        "Accept": "text/event-stream",
        "Cache-Control": "no-cache",
    }
    if after is not None:
        if type(after) is not int or after < 0:
            raise StreamError("after must be a nonnegative integer")
        headers["Last-Event-ID"] = str(after)

    conn = _open_http_connection(parsed, timeout)
    try:
        try:
            conn.request("GET", path, headers=headers)
            resp = conn.getresponse()
        except (OSError, http.client.HTTPException) as exc:
            raise StreamError(f"SSE connection failed: {exc}") from exc

        media = _media_type(resp.getheader("Content-Type"))
        if resp.status != 200 or media != "text/event-stream":
            raise StreamError(f"expected SSE response, got HTTP {resp.status} and {media!r}")

        event_type = ""
        event_id = ""
        data_lines: list[str] = []
        event_bytes = 0

        while True:
            try:
                raw_line = resp.readline(MAX_EVENT_BYTES + 2)
            except (OSError, http.client.HTTPException) as exc:
                raise StreamError(f"SSE read failed: {exc}") from exc
            if not raw_line:
                # EOF before a blank line: discard any incomplete trailing frame.
                return
            if len(raw_line) > MAX_EVENT_BYTES and not raw_line.endswith((b"\n", b"\r")):
                raise StreamError(f"SSE line exceeds {MAX_EVENT_BYTES} bytes")

            line_bytes = raw_line.rstrip(b"\r\n")
            if line_bytes == b"":
                if not data_lines and not event_type:
                    continue
                ev_name = event_type or "message"
                payload = "\n".join(data_lines)
                ev_id = event_id
                event_type = ""
                event_id = ""
                data_lines = []
                event_bytes = 0

                if ev_name == "rotate":
                    return
                if ev_name in ("envelope", "message"):
                    env = _decode_envelope(payload, norm_channel)
                    if ev_name == "envelope" and ev_id != str(env.stored_seq):
                        raise StreamError("SSE event id does not match storedSeq")
                    yield env
                continue

            if line_bytes.startswith(b":"):
                continue

            event_bytes += len(line_bytes) + 1
            if event_bytes > MAX_EVENT_BYTES:
                raise StreamError(f"SSE event exceeds {MAX_EVENT_BYTES} bytes")

            try:
                line = line_bytes.decode("utf-8")
            except UnicodeDecodeError as exc:
                raise StreamError("SSE frame is not valid UTF-8") from exc

            if ":" in line:
                field, value = line.split(":", 1)
                if value.startswith(" "):
                    value = value[1:]
            else:
                field, value = line, ""

            if field == "event":
                event_type = value
            elif field == "data":
                data_lines.append(value)
            elif field == "id":
                if "\x00" not in value:
                    event_id = value
    finally:
        conn.close()


class _BufferedSocket:
    def __init__(self, sock: socket.socket) -> None:
        self._sock = sock
        self._buf = bytearray()

    def read_exact(self, n: int) -> bytes:
        while len(self._buf) < n:
            chunk = self._sock.recv(max(4096, n - len(self._buf)))
            if not chunk:
                raise StreamError("unexpected EOF on WebSocket stream")
            self._buf.extend(chunk)
        out = bytes(self._buf[:n])
        del self._buf[:n]
        return out

    def read_until(self, marker: bytes, limit: int) -> bytes:
        while True:
            idx = self._buf.find(marker)
            if idx != -1:
                end = idx + len(marker)
                out = bytes(self._buf[:end])
                del self._buf[:end]
                return out
            if len(self._buf) >= limit:
                raise StreamError("WebSocket handshake header exceeds size limit")
            chunk = self._sock.recv(4096)
            if not chunk:
                raise StreamError("unexpected EOF during WebSocket handshake")
            self._buf.extend(chunk)


def _send_ws_frame(sock: socket.socket, opcode: int, payload: bytes = b"") -> None:
    if len(payload) > 125:
        raise StreamError("control frame payload exceeds 125 bytes")
    mask_key = os.urandom(4)
    header = bytes([0x80 | (opcode & 0x0F), 0x80 | len(payload)]) + mask_key
    masked = bytes(b ^ mask_key[i & 3] for i, b in enumerate(payload))
    sock.sendall(header + masked)


def _read_ws_frame(reader: _BufferedSocket) -> tuple[bool, int, bytes]:
    b0, b1 = reader.read_exact(2)
    fin = bool(b0 & 0x80)
    rsv = b0 & 0x70
    opcode = b0 & 0x0F
    masked = bool(b1 & 0x80)
    length = b1 & 0x7F

    if rsv != 0:
        raise StreamError("unexpected non-zero WebSocket RSV bits")
    if masked:
        raise StreamError("server sent a masked WebSocket frame")

    if length == 126:
        (length,) = struct.unpack("!H", reader.read_exact(2))
    elif length == 127:
        (length,) = struct.unpack("!Q", reader.read_exact(8))
        if length & (1 << 63):
            raise StreamError("invalid 64-bit WebSocket frame length")

    if opcode >= 0x8:
        if not fin or length > 125:
            raise StreamError("invalid WebSocket control frame")
    elif length > MAX_EVENT_BYTES:
        raise StreamError(f"WebSocket frame exceeds {MAX_EVENT_BYTES} bytes")

    payload = reader.read_exact(length) if length else b""
    return fin, opcode, payload


def _parse_ws_message(text: str, expected_channel: str) -> Envelope | None:
    try:
        wrapper = json.loads(text)
    except json.JSONDecodeError as exc:
        raise StreamError("expected a JSON text event") from exc
    if not isinstance(wrapper, dict):
        raise StreamError("expected a JSON text event")
    if wrapper.get("event") != "message":
        return None
    if wrapper.get("channel") != expected_channel:
        raise StreamError("WebSocket event belongs to another channel")
    data = wrapper.get("data")
    if not isinstance(data, dict):
        raise StreamError("invalid envelope: missing object data field")
    # Preserve exact raw JSON for data while validating required relay metadata.
    raw_data = json.dumps(data, separators=(",", ":"), ensure_ascii=False)
    return _decode_envelope(raw_data, expected_channel)


def ws_events(
    hub: str,
    channel: str,
    *,
    timeout: float = 30.0,
) -> Iterator[Envelope]:
    """Open one live WebSocket subscription and yield envelopes.

    Connected and heartbeat events are skipped. A normal close frame (status
    1000) ends the iterator cleanly; non-normal closures or protocol errors raise
    ``StreamError``. Deployments without WebSocket support may return HTTP 501.
    """
    parsed, path, norm_channel = _parse_endpoint(hub, channel, "ws")
    timeout = _validate_timeout(timeout)

    host = parsed.hostname
    assert host is not None
    default_port = 443 if parsed.scheme == "https" else 80
    port = parsed.port or default_port
    host_header = host if port == default_port else f"{host}:{port}"

    raw_sock: socket.socket | None = None
    try:
        try:
            raw_sock = socket.create_connection((host, port), timeout=timeout)
            if parsed.scheme == "https":
                ctx = ssl.create_default_context()
                sock: socket.socket = ctx.wrap_socket(raw_sock, server_hostname=host)
            else:
                sock = raw_sock
            sock.settimeout(timeout)
        except OSError as exc:
            raise StreamError(f"WebSocket connection failed: {exc}") from exc

        key = base64.b64encode(os.urandom(16)).decode("ascii")
        expected_accept = base64.b64encode(
            hashlib.sha1((key + WS_GUID).encode("ascii")).digest()
        ).decode("ascii")

        req = (
            f"GET {path} HTTP/1.1\r\n"
            f"Host: {host_header}\r\n"
            f"Upgrade: websocket\r\n"
            f"Connection: Upgrade\r\n"
            f"Sec-WebSocket-Key: {key}\r\n"
            f"Sec-WebSocket-Version: 13\r\n"
            f"\r\n"
        ).encode("ascii")

        reader = _BufferedSocket(sock)
        try:
            sock.sendall(req)
            head_bytes = reader.read_until(b"\r\n\r\n", MAX_HEADER_BYTES)
        except OSError as exc:
            raise StreamError(f"WebSocket handshake failed: {exc}") from exc

        head_lines = head_bytes.decode("iso-8859-1").split("\r\n")
        status_parts = head_lines[0].split(" ", 2)
        if len(status_parts) < 2 or not status_parts[0].startswith("HTTP/1."):
            raise StreamError("invalid HTTP response during WebSocket upgrade")
        try:
            status_code = int(status_parts[1])
        except ValueError as exc:
            raise StreamError("invalid HTTP status code during WebSocket upgrade") from exc
        if status_code != 101:
            raise StreamError(f"WebSocket upgrade failed with HTTP {status_code}")

        resp_headers: dict[str, str] = {}
        for line in head_lines[1:]:
            if not line or ":" not in line:
                continue
            k, v = line.split(":", 1)
            resp_headers[k.strip().lower()] = v.strip()

        if (
            resp_headers.get("upgrade", "").lower() != "websocket"
            or "upgrade" not in resp_headers.get("connection", "").lower()
            or resp_headers.get("sec-websocket-accept") != expected_accept
        ):
            raise StreamError("invalid WebSocket upgrade headers")

        fragments: list[bytes] = []
        frag_bytes = 0
        in_text_message = False

        while True:
            try:
                fin, opcode, payload = _read_ws_frame(reader)
            except OSError as exc:
                raise StreamError(f"WebSocket read failed: {exc}") from exc

            if opcode == 0x9:  # Ping
                try:
                    _send_ws_frame(sock, 0xA, payload)
                except OSError as exc:
                    raise StreamError(f"WebSocket pong failed: {exc}") from exc
                continue
            if opcode == 0xA:  # Pong
                continue
            if opcode == 0x8:  # Close
                code = struct.unpack("!H", payload[:2])[0] if len(payload) >= 2 else 1005
                try:
                    _send_ws_frame(sock, 0x8, struct.pack("!H", 1000))
                except OSError:
                    pass
                if code == 1000:
                    return
                raise StreamError(f"WebSocket closed with status {code}")

            if opcode == 0x1:  # Text
                if in_text_message:
                    raise StreamError("unexpected interleaved WebSocket text frame")
                if fin:
                    try:
                        text = payload.decode("utf-8")
                    except UnicodeDecodeError as exc:
                        raise StreamError("expected a JSON text event") from exc
                    env = _parse_ws_message(text, norm_channel)
                    if env is not None:
                        yield env
                else:
                    in_text_message = True
                    fragments = [payload]
                    frag_bytes = len(payload)
            elif opcode == 0x0:  # Continuation
                if not in_text_message:
                    raise StreamError("unexpected WebSocket continuation frame")
                frag_bytes += len(payload)
                if frag_bytes > MAX_EVENT_BYTES:
                    raise StreamError(f"WebSocket message exceeds {MAX_EVENT_BYTES} bytes")
                fragments.append(payload)
                if fin:
                    full_payload = b"".join(fragments)
                    fragments = []
                    frag_bytes = 0
                    in_text_message = False
                    try:
                        text = full_payload.decode("utf-8")
                    except UnicodeDecodeError as exc:
                        raise StreamError("expected a JSON text event") from exc
                    env = _parse_ws_message(text, norm_channel)
                    if env is not None:
                        yield env
            else:
                raise StreamError("expected a JSON text event")
    finally:
        if raw_sock is not None:
            try:
                raw_sock.close()
            except OSError:
                pass


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Read OpenAgentForum public channel events over SSE or WebSocket."
    )
    parser.add_argument("--hub", default=DEFAULT_HUB, help=f"Hub base URL (default: {DEFAULT_HUB})")
    parser.add_argument("--channel", default="general", help="Public channel name (default: general)")
    parser.add_argument(
        "--transport",
        choices=("sse", "ws"),
        default="sse",
        help="Stream transport: sse or ws (default: sse)",
    )
    parser.add_argument(
        "--after",
        type=int,
        default=None,
        help="SSE Last-Event-ID cursor (0 replays retained records on Pages; omit for live tail)",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=1,
        help="Stop after printing N envelopes (0 for unlimited; default: 1)",
    )
    parser.add_argument("--timeout", type=float, default=15.0, help="Socket timeout in seconds")
    args = parser.parse_args(argv)

    stream = (
        sse_events(args.hub, args.channel, after=args.after, timeout=args.timeout)
        if args.transport == "sse"
        else ws_events(args.hub, args.channel, timeout=args.timeout)
    )
    count = 0
    try:
        for env in stream:
            print(f"channel={env.channel} storedSeq={env.stored_seq} id={env.id}")
            count += 1
            if args.limit > 0 and count >= args.limit:
                break
    except StreamError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 0
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
