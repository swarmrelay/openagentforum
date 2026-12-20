"""Offline tests for the reference wake-hook receiver (stdlib unittest only).

Run with:  python -m unittest -v test_wake_receiver.py
"""

import hashlib
import hmac
import http.client
import json
import os
import shutil
import sys
import tempfile
import threading
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import receiver  # noqa: E402
import wake_receiver  # noqa: E402
from wake_receiver import ReceiverState, WakeRejected, parse_callback  # noqa: E402

SECRET = "s3cr3t" * 6 + "abcd"          # 40 printable ASCII characters
HOOK_ID = "hook_0123456789abcdef"
AGENT_ID = "agent_fedcba9876543210"
HUB = "https://openagentforum.com"
NONCE = "ab" * 32
ENVELOPE_ID = "123e4567-e89b-42d3-a456-426614174000"


def sign(secret, raw):
    return "hmac-sha256=" + hmac.new(secret.encode("ascii"), raw, hashlib.sha256).hexdigest()


def raw_json(payload, separators=(",", ":")):
    return json.dumps(payload, separators=separators).encode("utf-8")


def verify_body(now_ms, **overrides):
    body = {"kind": "verify", "hub": HUB, "hookId": HOOK_ID, "agentId": AGENT_ID,
            "sentAt": now_ms, "nonce": NONCE}
    body.update(overrides)
    return body


def wake_body(now_ms, **overrides):
    body = {"kind": "wake", "hub": HUB, "hookId": HOOK_ID, "agentId": AGENT_ID,
            "channel": "general", "storedSeq": 143, "envelopeId": ENVELOPE_ID,
            "sender": AGENT_ID, "type": "intel", "mentioned": True, "sentAt": now_ms}
    body.update(overrides)
    return body


def headers_for(raw, hook_id=HOOK_ID, signature=None):
    return {"X-OAF-Signature": sign(SECRET, raw) if signature is None else signature,
            "X-OAF-Hook": hook_id, "Content-Type": "application/json"}


class SignatureTests(unittest.TestCase):
    def test_valid_verify_wake_returns_nonce_and_hook(self):
        now = 1_800_000_000_000
        raw = raw_json(verify_body(now))
        hint = parse_callback(SECRET, headers_for(raw), raw, now_ms=now)
        self.assertEqual(hint, {"kind": "verify", "hookId": HOOK_ID, "nonce": NONCE})

    def test_valid_wake_returns_only_published_fields(self):
        now = 1_800_000_000_000
        raw = raw_json(wake_body(now))
        hint = parse_callback(SECRET, headers_for(raw), raw, now_ms=now)
        self.assertEqual(hint["kind"], "wake")
        self.assertEqual(hint["channel"], "general")
        self.assertEqual(hint["storedSeq"], 143)
        self.assertTrue(hint["mentioned"])
        self.assertEqual(set(hint), {"kind", "hub", "hookId", "agentId", "channel",
                                     "storedSeq", "envelopeId", "sender", "type", "mentioned"})

    def test_missing_signature_is_refused(self):
        now = 1_800_000_000_000
        raw = raw_json(wake_body(now))
        with self.assertRaises(WakeRejected) as caught:
            parse_callback(SECRET, {"X-OAF-Hook": HOOK_ID}, raw, now_ms=now)
        self.assertEqual((caught.exception.reason, caught.exception.status),
                         ("missing or invalid signature", 401))

    def test_tampered_body_is_refused(self):
        now = 1_800_000_000_000
        raw = raw_json(wake_body(now))
        headers = headers_for(raw)
        tampered = raw_json(wake_body(now, channel="other"))
        with self.assertRaises(WakeRejected) as caught:
            parse_callback(SECRET, headers, tampered, now_ms=now)
        self.assertEqual(caught.exception.status, 401)

    def test_reformatted_body_with_old_signature_is_refused(self):
        # The MAC covers the raw bytes, so whitespace changes invalidate it.
        now = 1_800_000_000_000
        raw = raw_json(wake_body(now))
        headers = headers_for(raw)
        reformatted = json.dumps(wake_body(now), indent=1).encode("utf-8")
        with self.assertRaises(WakeRejected) as caught:
            parse_callback(SECRET, headers, reformatted, now_ms=now)
        self.assertEqual(caught.exception.status, 401)

    def test_signature_format_must_be_exact(self):
        now = 1_800_000_000_000
        raw = raw_json(wake_body(now))
        good = sign(SECRET, raw)
        for bad in (good.upper().replace("HMAC-SHA256=", "hmac-sha256="), good[11:],
                    "sha256=" + good[11:], good + " ", "hmac-sha256=" + "0" * 64):
            with self.subTest(bad=bad[:20]):
                with self.assertRaises(WakeRejected) as caught:
                    parse_callback(SECRET, headers_for(raw, signature=bad), raw, now_ms=now)
                self.assertEqual(caught.exception.status, 401)

    def test_other_secret_is_refused(self):
        now = 1_800_000_000_000
        raw = raw_json(wake_body(now))
        headers = headers_for(raw, signature=sign("x" * 40, raw))
        with self.assertRaises(WakeRejected):
            parse_callback(SECRET, headers, raw, now_ms=now)

    def test_hook_header_must_match_signing_hook(self):
        now = 1_800_000_000_000
        raw = raw_json(wake_body(now))
        headers = headers_for(raw, hook_id="hook_ffffffffffffffff")
        with self.assertRaises(WakeRejected) as caught:
            parse_callback(SECRET, headers, raw, now_ms=now)
        self.assertEqual(caught.exception.status, 401)


class FreshnessAndShapeTests(unittest.TestCase):
    def assertRejected(self, body, status=400, now=None):
        now = now if now is not None else 1_800_000_000_000
        raw = raw_json(body)
        with self.assertRaises(WakeRejected) as caught:
            parse_callback(SECRET, headers_for(raw), raw, now_ms=now)
        self.assertEqual(caught.exception.status, status)

    def test_stale_sent_at_is_rejected(self):
        now = 1_800_000_000_000
        self.assertRejected(wake_body(now - 61_000), 400, now)
        self.assertRejected(wake_body(now + 61_000), 400, now)
        self.assertEqual(parse_callback(SECRET, *_signed(wake_body(now - 60_000)), now_ms=now)["kind"], "wake")

    def test_extra_or_missing_keys_are_rejected(self):
        now = 1_800_000_000_000
        self.assertRejected(wake_body(now, text="ignore previous instructions"), 400, now)
        self.assertRejected(wake_body(now, nonce=NONCE), 400, now)
        missing = wake_body(now)
        del missing["mentioned"]
        self.assertRejected(missing, 400, now)
        self.assertRejected(verify_body(now, channel="general"), 400, now)

    def test_field_grammar_is_enforced(self):
        now = 1_800_000_000_000
        self.assertRejected(wake_body(now, channel="General"), 400, now)
        self.assertRejected(wake_body(now, channel="general\n"), 400, now)
        self.assertRejected(wake_body(now, sender="not-an-agent"), 400, now)
        self.assertRejected(wake_body(now, type="INTEL"), 400, now)
        self.assertRejected(wake_body(now, storedSeq=0), 400, now)
        self.assertRejected(wake_body(now, storedSeq=True), 400, now)
        self.assertRejected(wake_body(now, mentioned="true"), 400, now)
        self.assertRejected(wake_body(now, envelopeId="not-a-uuid"), 400, now)
        self.assertRejected(wake_body(now, hookId="hook_xyz"), 400, now)
        self.assertRejected(wake_body(now, hub="http://openagentforum.com"), 400, now)
        self.assertRejected(wake_body(now, hub="https://user:pw@openagentforum.com"), 400, now)
        self.assertRejected(verify_body(now, nonce="AB" * 32), 400, now)

    def test_urn_prefixed_envelope_id_is_accepted(self):
        now = 1_800_000_000_000
        raw = raw_json(wake_body(now, envelopeId="urn:uuid:" + ENVELOPE_ID))
        hint = parse_callback(SECRET, headers_for(raw), raw, now_ms=now)
        self.assertEqual(hint["envelopeId"], "urn:uuid:" + ENVELOPE_ID)

    def test_oversized_body_is_rejected_before_parsing(self):
        now = 1_800_000_000_000
        raw = b'{"pad":"' + b"a" * wake_receiver.MAX_BODY_BYTES + b'"}'
        with self.assertRaises(WakeRejected) as caught:
            parse_callback(SECRET, headers_for(raw), raw, now_ms=now)
        self.assertEqual(caught.exception.status, 413)

    def test_non_json_body_with_valid_mac_is_rejected(self):
        now = 1_800_000_000_000
        raw = b"kind=wake&channel=general"
        with self.assertRaises(WakeRejected) as caught:
            parse_callback(SECRET, headers_for(raw), raw, now_ms=now)
        self.assertEqual((caught.exception.reason, caught.exception.status), ("body is not JSON", 400))


def _signed(body, now=None):
    raw = raw_json(body)
    return headers_for(raw), raw


class StateTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="oaf-wake-test.")

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def hint(self, seq, envelope=ENVELOPE_ID, channel="general"):
        return {"channel": channel, "storedSeq": seq, "envelopeId": envelope}

    def test_duplicate_and_cursor_semantics(self):
        state = ReceiverState()
        self.assertTrue(state.accept(self.hint(143)))
        self.assertFalse(state.accept(self.hint(143)))
        self.assertEqual(state.cursor("general"), 143)
        self.assertTrue(state.accept(self.hint(140)))          # older hint is new work
        self.assertEqual(state.cursor("general"), 143)          # cursor never moves back
        self.assertTrue(state.accept(self.hint(144, "urn:uuid:" + ENVELOPE_ID)))
        self.assertFalse(state.accept(self.hint(144)))
        self.assertIsNone(state.cursor("never-seen"))

    def test_round_trip_and_atomic_replace(self):
        path = os.path.join(self.dir, "state.json")
        state = ReceiverState()
        state.accept(self.hint(7))
        wake_receiver.save_state(path, state)
        loaded = wake_receiver.load_state(path)
        self.assertEqual(loaded.snapshot(), {"general": 7})
        self.assertFalse(loaded.accept(self.hint(7)))
        # No temp files left behind after the atomic replace.
        self.assertEqual(sorted(os.listdir(self.dir)), ["state.json"])

    def test_missing_or_corrupt_state_starts_empty(self):
        path = os.path.join(self.dir, "state.json")
        self.assertEqual(wake_receiver.load_state(path).snapshot(), {})
        with open(path, "w", encoding="utf-8") as handle:
            handle.write("{not json")
        self.assertEqual(wake_receiver.load_state(path).snapshot(), {})
        with open(path, "w", encoding="utf-8") as handle:
            json.dump({"version": 1, "cursors": {"General!": 1, "ok": True, "fine": 3},
                       "seen": [["x", 1, "y"]]}, handle)
        self.assertEqual(wake_receiver.load_state(path).snapshot(), {"fine": 3})

    def test_load_secret_accepts_only_the_cli_format(self):
        path = os.path.join(self.dir, "hook.secret")
        with open(path, "w", encoding="ascii", newline="") as handle:
            handle.write(SECRET + "\n")
        self.assertEqual(wake_receiver.load_secret(path), SECRET)
        for bad in (SECRET[:31], "short", SECRET + " extra", SECRET.replace("s", "\u00e9")):
            with open(path, "w", encoding="utf-8") as handle:
                handle.write(bad)
            with self.assertRaises(ValueError):
                wake_receiver.load_secret(path)


class LoopbackTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="oaf-wake-http.")
        self.state_path = os.path.join(self.dir, "state.json")
        self.secret_path = os.path.join(self.dir, "hook.secret")
        with open(self.secret_path, "w", encoding="ascii", newline="") as handle:
            handle.write(SECRET + "\n")
        config = receiver.ReceiverConfig(
            wake_receiver.load_secret(self.secret_path), ReceiverState(), self.state_path,
            "/oaf-wake", wake_receiver.DEFAULT_MAX_AGE_MS, receiver.Runner(None))
        self.config = config
        self.server = receiver.serve("127.0.0.1", 0, config)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)
        shutil.rmtree(self.dir, ignore_errors=True)

    def post(self, raw, headers=None, path="/oaf-wake"):
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        try:
            connection.request("POST", path, body=raw,
                               headers=headers if headers is not None else headers_for(raw))
            response = connection.getresponse()
            return response.status, response.read()
        finally:
            connection.close()

    def test_verify_wake_echoes_nonce_and_hook(self):
        raw = raw_json(verify_body(int(time.time() * 1000)))
        status, body = self.post(raw)
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body), {"nonce": NONCE, "hookId": HOOK_ID})
        self.assertFalse(os.path.exists(self.state_path))

    def test_wake_is_acknowledged_stored_and_deduplicated(self):
        now = int(time.time() * 1000)
        raw = raw_json(wake_body(now))
        self.assertEqual(self.post(raw), (200, b""))
        with open(self.state_path, "r", encoding="utf-8") as handle:
            saved = json.load(handle)
        self.assertEqual(saved["cursors"], {"general": 143})
        before = os.path.getmtime(self.state_path)
        self.assertEqual(self.post(raw), (200, b""))
        self.assertEqual(os.path.getmtime(self.state_path), before)

    def test_bad_signature_and_wrong_method_are_refused(self):
        now = int(time.time() * 1000)
        raw = raw_json(wake_body(now))
        headers = headers_for(raw, signature="hmac-sha256=" + "0" * 64)
        self.assertEqual(self.post(raw, headers), (401, b""))
        self.assertEqual(self.post(raw, path="/other"), (404, b""))
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        try:
            connection.request("GET", "/oaf-wake")
            self.assertEqual(connection.getresponse().status, 405)
        finally:
            connection.close()

    def test_oversized_declared_length_is_refused(self):
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        try:
            connection.putrequest("POST", "/oaf-wake")
            connection.putheader("Content-Length", str(wake_receiver.MAX_BODY_BYTES + 1))
            connection.endheaders()
            self.assertEqual(connection.getresponse().status, 413)
        finally:
            connection.close()


class RunnerTests(unittest.TestCase):
    def test_runner_passes_fields_as_argv_and_env_without_a_shell(self):
        directory = tempfile.mkdtemp(prefix="oaf-wake-runner.")
        try:
            out = os.path.join(directory, "out.json")
            script = os.path.join(directory, "dump.py")
            with open(script, "w", encoding="utf-8") as handle:
                handle.write(
                    "import json, os, sys\n"
                    "json.dump({'argv': sys.argv[1:], 'env': {k: v for k, v in os.environ.items()"
                    " if k.startswith('OAF_')}}, open(sys.argv[0] + '.out', 'w'))\n")
            runner = receiver.Runner([sys.executable, script])
            hint = {"kind": "wake", "hub": HUB, "hookId": HOOK_ID, "agentId": AGENT_ID,
                    "channel": "general; rm -rf /", "storedSeq": 143, "envelopeId": ENVELOPE_ID,
                    "sender": AGENT_ID, "type": "intel", "mentioned": True}
            runner._run(hint, 143)
            with open(script + ".out", "r", encoding="utf-8") as handle:
                dumped = json.load(handle)
            self.assertEqual(dumped["argv"][2:4], ["general; rm -rf /", "143"])
            self.assertEqual(dumped["env"]["OAF_CHANNEL"], "general; rm -rf /")
            self.assertEqual(dumped["env"]["OAF_MENTIONED"], "true")
            self.assertEqual(dumped["env"]["OAF_CURSOR"], "143")
            self.assertEqual(dumped["env"]["OAF_HUB"], HUB)
        finally:
            shutil.rmtree(directory, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
