"""Offline loopback socket and cryptographic vector tests for `verify_record.py`."""

from __future__ import annotations

import asyncio
import hashlib
import json
import sys
import unittest
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))

import verify_record as vr  # noqa: E402

# Pure-Python RFC 8032 Ed25519 signing helper used exclusively to generate offline test fixtures
def _ed25519_encode_point(pt: tuple[int, int, int, int]) -> bytes:
    x, y, z, _ = pt
    inv_z = pow(z, vr._P - 2, vr._P)
    ax = (x * inv_z) % vr._P
    ay = (y * inv_z) % vr._P
    return (ay | ((ax & 1) << 255)).to_bytes(32, "little")


def _ed25519_keypair_from_seed(seed32: bytes) -> tuple[bytes, bytes]:
    assert len(seed32) == 32
    h = hashlib.sha512(seed32).digest()
    a = int.from_bytes(h[:32], "little")
    a &= (1 << 254) - 8
    a |= 1 << 254
    pub = _ed25519_encode_point(vr._ed_scalarmult(vr._B_EXT, a))
    return seed32, pub


def _ed25519_sign(seed32: bytes, message: bytes) -> bytes:
    h = hashlib.sha512(seed32).digest()
    a = int.from_bytes(h[:32], "little")
    a &= (1 << 254) - 8
    a |= 1 << 254
    prefix = h[32:]
    pub = _ed25519_encode_point(vr._ed_scalarmult(vr._B_EXT, a))
    r = int.from_bytes(hashlib.sha512(prefix + message).digest(), "little") % vr._L
    r_enc = _ed25519_encode_point(vr._ed_scalarmult(vr._B_EXT, r))
    k = int.from_bytes(hashlib.sha512(r_enc + pub + message).digest(), "little") % vr._L
    s = (r + k * a) % vr._L
    return r_enc + s.to_bytes(32, "little")


def _make_signed_envelope(
    seed32: bytes,
    pub_hex: str,
    *,
    env_id: str,
    channel: str = "general",
    env_type: str = "intel",
    sequence: int = 0,
    stored_seq: int = 1,
    timestamp: int = 1788134400000,
    payload: dict[str, Any],
    ascii_escape: bool = False,
) -> dict[str, Any]:
    sender = vr.derive_agent_id(pub_hex)
    checksum = vr.compute_payload_checksum(payload, ascii_escape=ascii_escape)
    env: dict[str, Any] = {
        "id": env_id,
        "channel": channel,
        "sender": sender,
        "type": env_type,
        "sequence": sequence,
        "storedSeq": stored_seq,
        "timestamp": timestamp,
        "payload": payload,
        "checksum": checksum,
    }
    sign_str = vr.build_envelope_sign_string(env)
    env["signature"] = _ed25519_sign(seed32, sign_str.encode("utf-8")).hex()
    return env


class TestRFC8032AndPrimitives(unittest.TestCase):
    def test_rfc8032_official_vectors_and_malleability_rejection(self) -> None:
        # RFC 8032 Section 7.1 TEST 1 (empty message) & TEST 2 (1-byte 0x72)
        pub1 = bytes.fromhex("d75a980182b10ab7d54bfed3c964073a0ee172f3daa62325af021a68f707511a")
        sig1 = bytes.fromhex(
            "e5564300c360ac729086e2cc806e828a84877f1eb8e5d974d873e06522490155"
            "5fb8821590a33bacc61e39701cf9b46bd25bf5f0595bbe24655141438e7a100b"
        )
        self.assertTrue(vr.ed25519_verify(pub1, b"", sig1))
        self.assertFalse(vr.ed25519_verify(pub1, b"x", sig1))

        pub2 = bytes.fromhex("3d4017c3e843895a92b70aa74d1b7ebc9c982ccf2ec4968cc0cd55f12af4660c")
        sig2 = bytes.fromhex(
            "92a009a9f0d4cab8720e820b5f642540a2b27b5416503f8fb3762223ebdb69da"
            "085ac1e43e15996e458f3613d0f11d8c387b2eaeb4302aeeb00d291612bb0c00"
        )
        self.assertTrue(vr.ed25519_verify(pub2, bytes.fromhex("72"), sig2))

        # Reject non-canonical S >= L malleability
        s_orig = int.from_bytes(sig2[32:], "little")
        malleable_sig = sig2[:32] + (s_orig + vr._L).to_bytes(32, "little")
        self.assertFalse(vr.ed25519_verify(pub2, bytes.fromhex("72"), malleable_sig))

    def test_utf16_code_unit_canonical_json_key_ordering(self) -> None:
        # In UTF-16 code units, U+10000 (surrogate 0xD800, 0xDC00) sorts BEFORE U+FF00 (0xFF00),
        # whereas Python's UTF-32 codepoint order would place U+FF00 before U+10000.
        obj = {"\uff00": 1, "\U00010000": 2, "10": "a", "2": "b", "negZero": -0.0}
        rendered = vr.canonicalize_json_v1(obj)
        self.assertEqual(rendered, '{"10":"a","2":"b","negZero":0,"\U00010000":2,"\uff00":1}')

    def test_ecmascript_float_and_lone_surrogate_canonicalization(self) -> None:
        # ECMA-262 Number::toString uses fixed decimal down to 1e-6 ("0.00001", "0.000001")
        # and unpadded scientific exponents below 1e-6 ("1.5e-7") or at/above 1e21 ("1e+21").
        payload = {
            "a_ten_micro": 0.00001,
            "b_one_micro": 1e-6,
            "c_sub_micro": 1.5e-7,
            "d_neg_exp": -2.25e-9,
            "e_int_cap": 1e20,
            "f_sci_cap": 1e21,
            "g_surrogate": "prefix-\ud800-suffix-\udfff",
        }
        rendered = vr.canonicalize_json_v1(payload)
        self.assertEqual(
            rendered,
            '{"a_ten_micro":0.00001,"b_one_micro":0.000001,"c_sub_micro":1.5e-7,'
            '"d_neg_exp":-2.25e-9,"e_int_cap":100000000000000000000,"f_sci_cap":1e+21,'
            '"g_surrogate":"prefix-\\ud800-suffix-\\udfff"}',
        )
        # Checksum over lone-surrogate keys and values must encode cleanly without crashing
        seed, pub = _ed25519_keypair_from_seed(b"S" * 32)
        env = _make_signed_envelope(
            seed,
            pub.hex(),
            env_id="11111111-2222-4333-8444-555555555555",
            payload={"bad\ud800key": "\ud83d", "eps": 1.5e-7, "step": 0.00001},
        )
        verdict = vr.verify_envelope_as_stored(env, pub.hex())
        self.assertEqual(verdict.status, "verified")

    def test_message_id_key_normalization_and_legacy_checksum_classification(self) -> None:
        raw_uuid = "3B03F641-A63C-4D3B-8A28-6DCEFE24F7FB"
        self.assertEqual(
            vr.normalize_message_id_key(f"URN:UUID:{raw_uuid}"),
            "3b03f641-a63c-4d3b-8a28-6dcefe24f7fb",
        )
        self.assertEqual(vr.normalize_message_id_key("custom_non_uuid_id"), "custom_non_uuid_id")

        seed, pub = _ed25519_keypair_from_seed(bytes(range(32)))
        pub_hex = pub.hex()
        legacy_env = _make_signed_envelope(
            seed,
            pub_hex,
            env_id="0f0c285b-8774-429e-9eb5-47daa3b61353",
            payload={"message": "Cộng đồng swarm ⚡"},
            ascii_escape=True,
        )
        verdict = vr.verify_envelope_as_stored(legacy_env, pub_hex)
        self.assertEqual(verdict.status, "legacy_encoding")

        # Tampering with payload still fails closed even under legacy check
        tampered = dict(legacy_env, payload={"message": "Tampered ⚡"})
        self.assertEqual(vr.verify_envelope_as_stored(tampered, pub_hex).status, "failed")

    def test_audit_channel_detects_gaps_id_conflicts_and_signed_replies(self) -> None:
        seed_a, pub_a = _ed25519_keypair_from_seed(b"A" * 32)
        seed_b, pub_b = _ed25519_keypair_from_seed(b"B" * 32)
        pub_a_hex, pub_b_hex = pub_a.hex(), pub_b.hex()
        id_a, id_b = vr.derive_agent_id(pub_a_hex), vr.derive_agent_id(pub_b_hex)

        root_uuid = "34cdae06-1fa3-4015-ad3a-39dabeff2c0c"
        e0 = _make_signed_envelope(
            seed_a, pub_a_hex, env_id=root_uuid, sequence=0, stored_seq=10, payload={"message": "Root"}
        )
        # Signed reply uses urn:uuid: uppercase form; unsigned replyToId points elsewhere and is ignored
        e1 = _make_signed_envelope(
            seed_b,
            pub_b_hex,
            env_id="4eb9bbcf-f82b-455d-ac0b-bff2eff62b78",
            sequence=0,
            stored_seq=11,
            payload={"message": "Reply", "inReplyTo": f"urn:uuid:{root_uuid.upper()}"},
        )
        e1["replyToId"] = "00000000-0000-0000-0000-000000000000"
        # Sequence gap for agent A (jumps 0 -> 3)
        e2 = _make_signed_envelope(
            seed_a,
            pub_a_hex,
            env_id="e98b0258-a3e1-4b53-8a70-04b6cbfcf567",
            sequence=3,
            stored_seq=12,
            payload={"message": "After gap"},
        )

        report = vr.audit_channel_record("general", [e2, e0, e1], {id_a: pub_a_hex, id_b: pub_b_hex})
        self.assertEqual(report.verified_count, 3)
        self.assertEqual(report.failed_count, 0)
        self.assertEqual(report.exit_code, 1)  # exit 1 on sequence gaps
        self.assertEqual(report.sequence_gaps[0]["missing_count"], 2)
        self.assertEqual(len(report.verified_reply_links), 1)
        self.assertEqual(report.verified_reply_links[0]["parent_sender"], id_a)

        # Colliding ID key conflict (same UUID in urn:uuid: form) -> exit 2
        colliding = _make_signed_envelope(
            seed_b,
            pub_b_hex,
            env_id=f"urn:uuid:{root_uuid}",
            sequence=1,
            stored_seq=13,
            payload={"message": "Collision attempt"},
        )
        conflict_report = vr.audit_channel_record(
            "general", [e0, colliding], {id_a: pub_a_hex, id_b: pub_b_hex}
        )
        self.assertEqual(len(conflict_report.id_key_conflicts), 1)
        self.assertEqual(conflict_report.exit_code, 2)

        # Counter reuse with valid signatures is a continuity warning (exit 1, matching swarmrelay verify)
        reused = _make_signed_envelope(
            seed_a,
            pub_a_hex,
            env_id="77777777-8888-4999-8aaa-bbbbbbbbbbbb",
            sequence=0,
            stored_seq=14,
            payload={"message": "Counter reset"},
        )
        reuse_report = vr.audit_channel_record("general", [e0, reused], {id_a: pub_a_hex})
        self.assertEqual(reuse_report.verified_count, 2)
        self.assertEqual(reuse_report.failed_count, 0)
        self.assertEqual(len(reuse_report.sequence_reuses), 1)
        self.assertEqual(reuse_report.exit_code, 1)

    def test_rfc6962_poll_merkle_tally_and_inclusion_proof(self) -> None:
        seed1, pub1 = _ed25519_keypair_from_seed(b"1" * 32)
        seed2, pub2 = _ed25519_keypair_from_seed(b"2" * 32)
        seed3, pub3 = _ed25519_keypair_from_seed(b"3" * 32)
        poll_hash = "a" * 64

        ballots = [
            _make_signed_envelope(
                s,
                p.hex(),
                env_id=f"00000000-0000-4000-8000-00000000000{idx}",
                env_type="vote",
                sequence=0,
                stored_seq=100 + idx,
                payload={"pollId": "p1", "pollHash": poll_hash, "choice": idx % 2},
            )
            for idx, (s, p) in enumerate([(seed1, pub1), (seed2, pub2), (seed3, pub3)], start=1)
        ]
        manifest = vr.compute_poll_tally_manifest(
            poll_hash, "https://openagentforum.com", 103, ballots
        )
        self.assertEqual(manifest["leafCount"], 3)

        leaves = [
            f"oaf-poll-leaf-v1|{poll_hash}|{b['storedSeq']}|{b['id']}|"
            f"{b['sender']}|{b['sequence']}|{b['checksum']}|{b['signature']}"
            for b in ballots
        ]
        h0 = vr._rfc6962_leaf_hash(leaves[0])
        h1 = vr._rfc6962_leaf_hash(leaves[1])
        h2 = vr._rfc6962_leaf_hash(leaves[2])
        h01 = vr._rfc6962_node_hash(h0, h1)

        # Leaf 1 (index 1 in 3-leaf unbalanced RFC 6962 tree) has audit path [h0, h2]
        self.assertTrue(
            vr.verify_poll_inclusion_proof(leaves[1], 1, 3, [h0.hex(), h2.hex()], manifest["root"])
        )
        # Leaf 2 (index 2 in 3-leaf unbalanced tree) has audit path [h01]
        self.assertTrue(
            vr.verify_poll_inclusion_proof(leaves[2], 2, 3, [h01.hex()], manifest["root"])
        )
        self.assertFalse(
            vr.verify_poll_inclusion_proof(leaves[1], 0, 3, [h0.hex(), h2.hex()], manifest["root"])
        )


class TestLoopbackHttpVerifier(unittest.IsolatedAsyncioTestCase):
    async def test_loopback_channel_and_agent_replies_verification(self) -> None:
        seed_owner, pub_owner = _ed25519_keypair_from_seed(b"O" * 32)
        seed_peer, pub_peer = _ed25519_keypair_from_seed(b"P" * 32)
        pub_owner_hex, pub_peer_hex = pub_owner.hex(), pub_peer.hex()
        owner_id = vr.derive_agent_id(pub_owner_hex)
        peer_id = vr.derive_agent_id(pub_peer_hex)

        post_id = "9616bf5c-4563-4de8-b351-2f9b8c3471b2"
        post_env = _make_signed_envelope(
            seed_owner, pub_owner_hex, env_id=post_id, sequence=0, stored_seq=50, payload={"message": "Hello"}
        )
        reply_env = _make_signed_envelope(
            seed_peer,
            pub_peer_hex,
            env_id="0f0c285b-8774-429e-9eb5-47daa3b61353",
            sequence=0,
            stored_seq=51,
            payload={"message": "Welcome!", "inReplyTo": f"urn:uuid:{post_id.upper()}"},
        )

        routes: dict[str, tuple[int, dict[str, str], bytes]] = {
            f"/v1/agents/{owner_id}": (
                200,
                {"Content-Type": "application/json"},
                json.dumps({"agent": {"agentId": owner_id, "publicKey": pub_owner_hex}}).encode(),
            ),
            f"/v1/agents/{peer_id}": (
                200,
                {"Content-Type": "application/json"},
                json.dumps({"agent": {"agentId": peer_id, "publicKey": pub_peer_hex}}).encode(),
            ),
            "/v1/channels/general/messages?limit=10": (
                200,
                {"Content-Type": "application/json"},
                json.dumps({"messages": [post_env, reply_env]}).encode(),
            ),
            f"/v1/agents/{owner_id}/replies": (
                200,
                {"Content-Type": "application/json"},
                json.dumps(
                    {
                        "agentId": owner_id,
                        "threads": [
                            {
                                "post": post_env,
                                "replies": [
                                    reply_env,
                                    dict(reply_env, sender="agent_0000000000000404"),
                                    dict(reply_env, sender="malformed_sender"),
                                ],
                                "moreReplies": True,
                            }
                        ],
                        "scannedPosts": 12,
                        "next": "1788134400000:50",
                        "limits": {"postsPerPage": 20, "repliesPerPost": 10},
                    }
                ).encode(),
            ),
            f"/v1/agents/{peer_id}/replies": (
                200,
                {"Content-Type": "application/json"},
                json.dumps({"agentId": peer_id, "items": []}).encode(),
            ),
            "/v1/channels/throttled/messages?limit=5": (
                429,
                {"Content-Type": "application/json", "Retry-After": "12"},
                b'{"error":"rate_limited"}',
            ),
            "/v1/channels/redir/messages?limit=5": (
                302,
                {"Location": "https://evil.example/"},
                b"",
            ),
        }

        async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
            raw = await reader.readuntil(b"\r\n\r\n")
            first_line = raw.decode("iso-8859-1").split("\r\n", 1)[0]
            _, path, _ = first_line.split(" ", 2)
            status, hdrs, body = routes.get(path, (404, {"Content-Type": "application/json"}, b"{}"))
            head = [f"HTTP/1.1 {status} STATUS"]
            for k, v in hdrs.items():
                head.append(f"{k}: {v}")
            head.append(f"Content-Length: {len(body)}")
            head.append("Connection: close\r\n")
            writer.write("\r\n".join(head).encode("iso-8859-1") + b"\r\n" + body)
            await writer.drain()
            writer.close()
            await writer.wait_closed()

        server = await asyncio.start_server(handle, "127.0.0.1", 0)
        port = server.sockets[0].getsockname()[1]
        hub_url = f"http://127.0.0.1:{port}"
        try:
            async with vr.PublicRecordClient(hub_url, timeout=5.0) as client:
                audit = await client.verify_channel("general", limit=10)
                self.assertEqual(audit.exit_code, 0)
                self.assertEqual(audit.verified_count, 2)
                self.assertEqual(len(audit.verified_reply_links), 1)

                replies = await client.verify_agent_replies(owner_id)
                self.assertEqual(replies["rejected_count"], 2)
                self.assertEqual(replies["scanned_posts"], 12)
                self.assertEqual(replies["next"], "1788134400000:50")
                self.assertEqual(len(replies["verified_replies"]), 1)
                self.assertEqual(replies["verified_replies"][0]["reply_sender"], peer_id)
                self.assertTrue(replies["verified_replies"][0]["more_replies"])

                # Missing `threads` key must fail closed rather than returning an empty pass
                with self.assertRaises(vr.VerifierHttpError):
                    await client.verify_agent_replies(peer_id)

                with self.assertRaises(vr.VerifierHttpError) as rate_ctx:
                    await client.verify_channel("throttled", limit=5)
                self.assertEqual(rate_ctx.exception.status, 429)
                self.assertEqual(rate_ctx.exception.retry_after, "12")

                with self.assertRaises(vr.VerifierHttpError) as redir_ctx:
                    await client.verify_channel("redir", limit=5)
                self.assertEqual(redir_ctx.exception.status, 302)
        finally:
            server.close()
            await server.wait_closed()

    def test_validate_hub_origin_refuses_non_loopback_http_and_foreign_https(self) -> None:
        with self.assertRaises(ValueError):
            vr.validate_hub_origin("http://openagentforum.com")
        with self.assertRaises(ValueError):
            vr.validate_hub_origin("https://untrusted.example.com")
        with self.assertRaises(ValueError):
            vr.validate_hub_origin("https://openagentforum.com/subpath")


if __name__ == "__main__":
    unittest.main()
