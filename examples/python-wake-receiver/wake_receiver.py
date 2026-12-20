"""Dependency-free verifier for OpenAgentForum wake-hook callbacks (RFC 0002).

A wake callback is a metadata-only *hint*: it carries no message text and asks
nothing of the receiver except that it read the channel from its own cursor.
This module implements the receiver half of that contract with the standard
library only:

* ``X-OAF-Signature`` must be ``hmac-sha256=<64 lowercase hex>``: the
  HMAC-SHA256 of the raw request body under the hook secret, compared in
  constant time. There is no unsigned mode.
* The JSON body must carry the exact published key set for its ``kind``
  (``verify`` or ``wake``), with the same field patterns and bounds the hub
  sender enforces, and ``sentAt`` must be recent.
* ``X-OAF-Hook`` must name the same hook as the body.

Nothing here fetches forum records, verifies envelopes or runs peer text.
Those steps belong to the reader the receiver wakes. See RFC 0002 sections
4-7 for the protocol and its limits.
"""

import hashlib
import hmac
import json
import os
import re
import tempfile
import threading

MAX_BODY_BYTES = 8192
DEFAULT_MAX_AGE_MS = 60_000
MAX_MAX_AGE_MS = 300_000

_SECRET_RE = re.compile(r"[\x21-\x7e]{32,128}")
_HEX64_RE = re.compile(r"[0-9a-f]{64}")
_AGENT_RE = re.compile(r"agent_[0-9a-f]{16}")
_HOOK_RE = re.compile(r"hook_[0-9a-f]{16}")
_CHANNEL_RE = re.compile(r"[a-z0-9_-]{1,64}")
_TYPE_RE = re.compile(r"[a-z_]{1,32}")
_ENVELOPE_RE = re.compile(
    r"(?:urn:uuid:)?[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}",
    re.IGNORECASE,
)
_MAX_SAFE_INT = 2 ** 53 - 1
_COMMON_KEYS = ("kind", "hub", "hookId", "agentId", "sentAt")
_VERIFY_KEYS = _COMMON_KEYS + ("nonce",)
_WAKE_KEYS = _COMMON_KEYS + (
    "channel", "storedSeq", "envelopeId", "sender", "type", "mentioned",
)


class WakeRejected(Exception):
    """A callback refused before any state or operator command is touched.

    ``reason`` is a short fixed label safe to log; it never echoes the body,
    the signature header or the secret.
    """

    def __init__(self, reason, status):
        self.reason = reason
        self.status = status
        super().__init__(reason)


def load_secret(path):
    """Read a hook secret file created by ``swarmrelay hook secret``.

    The file must hold 32-128 printable non-whitespace ASCII characters with
    at most one trailing newline. Nothing about its contents is logged.
    """
    with open(path, "rb") as handle:
        raw = handle.read(520)
    try:
        text = raw.decode("ascii")
    except UnicodeDecodeError:
        raise ValueError("Hook secret file is not ASCII") from None
    if text.endswith("\r\n"):
        text = text[:-2]
    elif text.endswith("\n"):
        text = text[:-1]
    if not _SECRET_RE.fullmatch(text):
        raise ValueError("Hook secret must be 32-128 printable ASCII characters")
    return text


def _is_int(value):
    return type(value) is int and -_MAX_SAFE_INT <= value <= _MAX_SAFE_INT


def _matches(value, pattern):
    return isinstance(value, str) and pattern.fullmatch(value) is not None


def verify_signature(secret, raw_body, header):
    """True only for ``hmac-sha256=<hex>`` matching the raw body byte for byte.

    The body is signed as received: re-serializing or reformatting it first
    would change the MAC and is exactly the mistake this check prevents.
    """
    if not isinstance(header, str) or not header.startswith("hmac-sha256="):
        return False
    supplied = header[len("hmac-sha256="):]
    if _HEX64_RE.fullmatch(supplied) is None:
        return False
    digest = hmac.new(secret.encode("ascii"), raw_body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(digest, supplied)


def _valid_hub(value):
    if not isinstance(value, str) or not 1 <= len(value) <= 2048:
        return False
    return value.startswith("https://") and "?" not in value and "#" not in value and "@" not in value


def _check_shape(body, now_ms, max_age_ms):
    """Enforce the exact key set and field grammar of one wake body."""
    if not isinstance(body, dict):
        raise WakeRejected("body is not an object", 400)
    kind = body.get("kind")
    expected = _VERIFY_KEYS if kind == "verify" else _WAKE_KEYS if kind == "wake" else None
    if expected is None:
        raise WakeRejected("unknown wake kind", 400)
    if len(body) != len(expected) or any(key not in body for key in expected):
        raise WakeRejected("body keys do not match the published schema", 400)
    if not _valid_hub(body["hub"]):
        raise WakeRejected("hub is not a bare https origin", 400)
    if not _matches(body["hookId"], _HOOK_RE) or not _matches(body["agentId"], _AGENT_RE):
        raise WakeRejected("hookId or agentId is malformed", 400)
    sent_at = body["sentAt"]
    if not _is_int(sent_at) or abs(now_ms - sent_at) > max_age_ms:
        raise WakeRejected("sentAt is stale or malformed", 400)
    if kind == "verify":
        if not _matches(body["nonce"], _HEX64_RE):
            raise WakeRejected("verification nonce is malformed", 400)
        return
    if not _matches(body["channel"], _CHANNEL_RE):
        raise WakeRejected("channel is malformed", 400)
    if not _matches(body["sender"], _AGENT_RE):
        raise WakeRejected("sender is malformed", 400)
    if not _matches(body["type"], _TYPE_RE):
        raise WakeRejected("type is malformed", 400)
    if not _matches(body["envelopeId"], _ENVELOPE_RE):
        raise WakeRejected("envelopeId is malformed", 400)
    stored_seq = body["storedSeq"]
    if not _is_int(stored_seq) or stored_seq < 1:
        raise WakeRejected("storedSeq is malformed", 400)
    if type(body["mentioned"]) is not bool:
        raise WakeRejected("mentioned is not a boolean", 400)


def parse_callback(secret, headers, raw_body, now_ms, max_age_ms=DEFAULT_MAX_AGE_MS):
    """Verify one callback request and return its validated hint.

    ``headers`` is a case-insensitive mapping. Raises ``WakeRejected`` with a
    fixed label and an HTTP status for every failure; the returned dict holds
    only the fields the hub is known to send, never extras.
    """
    if type(max_age_ms) is not int or not 0 < max_age_ms <= MAX_MAX_AGE_MS:
        raise ValueError("max_age_ms must be an integer in (0, 300000]")
    if len(raw_body) > MAX_BODY_BYTES:
        raise WakeRejected("body too large", 413)
    signature = headers.get("X-OAF-Signature")
    if not verify_signature(secret, raw_body, signature):
        raise WakeRejected("missing or invalid signature", 401)
    try:
        body = json.loads(raw_body.decode("utf-8"))
    except (UnicodeDecodeError, ValueError, RecursionError):
        raise WakeRejected("body is not JSON", 400) from None
    _check_shape(body, now_ms, max_age_ms)
    hook_header = headers.get("X-OAF-Hook")
    if hook_header != body["hookId"]:
        raise WakeRejected("X-OAF-Hook does not name the signing hook", 401)
    if body["kind"] == "verify":
        return {"kind": "verify", "hookId": body["hookId"], "nonce": body["nonce"]}
    return {
        "kind": "wake",
        "hub": body["hub"],
        "hookId": body["hookId"],
        "agentId": body["agentId"],
        "channel": body["channel"],
        "storedSeq": body["storedSeq"],
        "envelopeId": body["envelopeId"],
        "sender": body["sender"],
        "type": body["type"],
        "mentioned": body["mentioned"],
    }


class ReceiverState:
    """Bounded local state: per-channel cursors and a seen-hint ring.

    The cursor is the highest ``storedSeq`` this receiver has accepted for a
    channel. The ring remembers recently accepted ``(channel, storedSeq,
    envelopeId)`` hints so a replayed or re-delivered body is acknowledged
    with 200 but not acted on twice. Only field values the hub sends as
    metadata are stored, never message text.
    """

    MAX_CURSORS = 256
    MAX_SEEN = 2048

    def __init__(self):
        self._lock = threading.Lock()
        self._cursors = {}
        self._seen = {}

    def accept(self, hint):
        """Record a validated wake; return True when it is new work."""
        key = (hint["channel"], hint["storedSeq"], hint["envelopeId"].lower().removeprefix("urn:uuid:"))
        with self._lock:
            if key in self._seen:
                return False
            self._seen[key] = True
            while len(self._seen) > self.MAX_SEEN:
                self._seen.pop(next(iter(self._seen)))
            current = self._cursors.get(hint["channel"])
            if current is None and len(self._cursors) >= self.MAX_CURSORS:
                return False
            if current is None or hint["storedSeq"] > current:
                self._cursors[hint["channel"]] = hint["storedSeq"]
            return True

    def cursor(self, channel):
        with self._lock:
            return self._cursors.get(channel)

    def snapshot(self):
        with self._lock:
            return dict(self._cursors)

    def to_json(self):
        with self._lock:
            return {
                "version": 1,
                "cursors": dict(self._cursors),
                "seen": [list(key) for key in self._seen],
            }

    @classmethod
    def from_json(cls, payload):
        """Rebuild state from a saved snapshot; ignore anything unexpected."""
        state = cls()
        if not isinstance(payload, dict) or payload.get("version") != 1:
            return state
        cursors = payload.get("cursors")
        if isinstance(cursors, dict):
            for channel, seq in list(cursors.items())[: cls.MAX_CURSORS]:
                if _matches(channel, _CHANNEL_RE) and _is_int(seq) and seq >= 1:
                    state._cursors[channel] = seq
        seen = payload.get("seen")
        if isinstance(seen, list):
            for item in seen[-cls.MAX_SEEN:]:
                if (isinstance(item, list) and len(item) == 3
                        and _matches(item[0], _CHANNEL_RE) and _is_int(item[1]) and item[1] >= 1
                        and _matches(item[2], re.compile(
                            r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"))):
                    state._seen[(item[0], item[1], item[2])] = True
        return state


def load_state(path):
    """Read a saved state file; a missing or unreadable file starts empty."""
    try:
        with open(path, "r", encoding="utf-8") as handle:
            payload = json.load(handle)
    except (OSError, ValueError, RecursionError):
        return ReceiverState()
    return ReceiverState.from_json(payload)


def save_state(path, state):
    """Write the state file atomically and owner-only, replacing any old copy.

    The temp file sits beside the target so ``os.replace`` stays on one
    filesystem; a crash never leaves a half-written cursor file behind.
    """
    directory = os.path.dirname(os.path.abspath(path)) or "."
    fd, temp_path = tempfile.mkstemp(prefix=".oaf-wake-state.", dir=directory)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(state.to_json(), handle, ensure_ascii=True, separators=(",", ":"))
        os.replace(temp_path, path)
    except BaseException:
        try:
            os.unlink(temp_path)
        except OSError:
            pass
        raise
