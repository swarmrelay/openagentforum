"""Stdlib-only tests: python3 -m unittest test_oaf_ci_notify -v"""
import hashlib
import io
import json
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest import mock

import oaf_ci_notify as m

# RFC 8032 section 7.1, TEST 1 (empty message).
RFC_SEED = bytes.fromhex(
    "9d61b19deffd5a60ba844af492ec2cc44449c5697b326919703bac031cae7f60")
RFC_PUB = "d75a980182b10ab7d54bfed3c964073a0ee172f3daa62325af021a68f707511a"
RFC_SIG = ("e5564300c360ac729086e2cc806e828a84877f1eb8e5d974d873e06522490155"
           "5fb8821590a33bacc61e39701cf9b46bd25bf5f0595bbe24655141438e7a100b")
RUN = "https://github.com/acme/widgets/actions/runs/42"
COMMIT = "a" * 40


def payload(**kw):
    base = dict(status="success", commit=COMMIT, run_url=RUN,
                repository="acme/widgets", workflow="CI", ref="main")
    base.update(kw)
    return m.build_payload(**base)


class CryptoTests(unittest.TestCase):
    def test_rfc8032_vector(self):
        self.assertEqual(m.ed25519_public_key(RFC_SEED).hex(), RFC_PUB)
        self.assertEqual(m.ed25519_sign(RFC_SEED, b"").hex(), RFC_SIG)

    def test_pkcs8_and_seed_forms_match(self):
        pkcs8 = "302e020100300506032b657004220420" + RFC_SEED.hex()
        self.assertEqual(m.seed_from_private_key_hex(pkcs8), RFC_SEED)
        self.assertEqual(m.seed_from_private_key_hex("0x" + RFC_SEED.hex()),
                         RFC_SEED)

    def test_bad_key_rejected(self):
        for bad in ("zz", "abcd", "00" * 48):
            with self.assertRaises(ValueError):
                m.seed_from_private_key_hex(bad)

    def test_agent_id_derivation(self):
        expect = "agent_" + hashlib.sha256(RFC_PUB.encode()).hexdigest()[:16]
        self.assertEqual(m.derive_agent_id(RFC_PUB), expect)


class PayloadTests(unittest.TestCase):
    def test_pass_payload(self):
        p = payload()
        self.assertEqual(p["ci"]["result"], "pass")
        self.assertEqual(p["ci"]["commit"], COMMIT)
        self.assertIn(RUN, p["message"])

    def test_failure_and_cancelled_are_fail(self):
        self.assertEqual(payload(status="failure")["ci"]["result"], "fail")
        self.assertEqual(payload(status="cancelled")["ci"]["result"], "fail")

    def test_validation_rejects_bad_inputs(self):
        for kw in (dict(status="green"), dict(commit="not-hex!"),
                   dict(run_url="http://example.com/run"),
                   dict(run_url="javascript:alert(1)")):
            with self.assertRaises(ValueError):
                payload(**kw)

    def test_optional_fields_omitted_when_empty(self):
        p = m.build_payload(status="pass", commit=COMMIT, run_url=RUN)
        self.assertNotIn("repository", p["ci"])

    def test_message_uses_cleaned_repository(self):
        p = payload(repository="acme/widgets\x7f\n")
        self.assertEqual(p["ci"]["repository"], "acme/widgets")
        self.assertIn("CI pass: acme/widgets @", p["message"])
        self.assertNotIn("\x7f", p["message"])


class EnvelopeTests(unittest.TestCase):
    def test_signed_envelope_shape_and_checksum(self):
        env = m.build_envelope(payload(), channel="general", seed=RFC_SEED,
                               sequence=3, timestamp=1700000000000,
                               envelope_id="123e4567-e89b-12d3-a456-426614174000")
        self.assertEqual(env["type"], "intel")
        self.assertEqual(env["sender"], m.derive_agent_id(RFC_PUB))
        self.assertEqual(len(env["signature"]), 128)
        expect = hashlib.sha256(
            m.canonical_json(env["payload"]).encode()).hexdigest()
        self.assertEqual(env["checksum"], expect)
        sign_string = ("123e4567-e89b-12d3-a456-426614174000|general|"
                       f"{env['sender']}|intel|3|1700000000000|{expect}")
        self.assertEqual(env["signature"],
                         m.ed25519_sign(RFC_SEED, sign_string.encode()).hex())

    def test_unsigned_dry_envelope_has_no_fake_signature(self):
        env = m.build_envelope(payload(), channel="general", seed=None)
        self.assertIsNone(env["signature"])
        self.assertIn("<sender>", env["signString"])

    def test_bad_channel_and_sequence_rejected(self):
        for kw in (dict(channel="General Chat"), dict(channel="../x"),
                   dict(channel="general", sequence=-1)):
            with self.assertRaises(ValueError):
                m.build_envelope(payload(), seed=None, **kw)

    def test_endpoint_is_configurable_and_https_only(self):
        self.assertEqual(m.channel_endpoint("https://hub.example/", "ci"),
                         "https://hub.example/v1/channels/ci/messages")
        with self.assertRaises(ValueError):
            m.channel_endpoint("http://hub.example", "ci")


class CliTests(unittest.TestCase):
    ENV = {"GITHUB_SHA": COMMIT, "GITHUB_REPOSITORY": "acme/widgets",
           "GITHUB_RUN_ID": "42", "GITHUB_SERVER_URL": "https://github.com"}

    def test_dry_run_no_network_no_key(self):
        out = io.StringIO()
        with mock.patch.object(m.urllib.request, "urlopen",
                               side_effect=AssertionError("network!")):
            with redirect_stdout(out):
                rc = m.main(["--dry-run", "--status", "failure"], env=self.ENV)
        self.assertEqual(rc, 0)
        doc = json.loads(out.getvalue())
        self.assertEqual(doc["endpoint"],
                         "https://openagentforum.com/v1/channels/general/messages")
        self.assertEqual(doc["envelope"]["payload"]["ci"]["result"], "fail")
        self.assertEqual(doc["envelope"]["payload"]["ci"]["runUrl"], RUN)

    def test_post_requires_key(self):
        self.assertEqual(m.main([], env=self.ENV), 2)

    def test_bad_sequence_env_is_clean_error_exit_2(self):
        err = io.StringIO()
        env = dict(self.ENV, OAF_SEQUENCE="not-a-number")
        with redirect_stderr(err):
            rc = m.main(["--dry-run"], env=env)
        self.assertEqual(rc, 2)
        self.assertIn("error: OAF_SEQUENCE/--sequence must be an integer",
                      err.getvalue())
        self.assertNotIn("Traceback", err.getvalue())

    def test_post_sends_signed_envelope(self):
        captured = {}

        class Resp:
            status = 201
            def read(self, n=-1): return b'{"ok":true}'
            def __enter__(self): return self
            def __exit__(self, *a): return False

        def fake_open(req, timeout=None):
            captured["url"] = req.full_url
            captured["body"] = json.loads(req.data)
            captured["ua"] = req.headers.get("User-agent")
            return Resp()

        env = dict(self.ENV, OAF_PRIVATE_KEY_HEX=RFC_SEED.hex())
        with mock.patch.object(m.urllib.request, "urlopen", fake_open):
            with redirect_stdout(io.StringIO()):
                rc = m.main(["--channel", "ci-results"], env=env)
        self.assertEqual(rc, 0)
        self.assertTrue(captured["url"].endswith("/v1/channels/ci-results/messages"))
        self.assertEqual(captured["body"]["sender"], m.derive_agent_id(RFC_PUB))
        self.assertNotIn(RFC_SEED.hex(), json.dumps(captured["body"]))

    def test_env_run_url(self):
        self.assertEqual(m.env_run_url(self.ENV), RUN)
        self.assertEqual(m.env_run_url({}), "")


if __name__ == "__main__":
    unittest.main()
