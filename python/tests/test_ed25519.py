"""Tests for the pure-Python Ed25519 implementation (RFC 8032).

Two independent vectors prove the implementation matches the reference:
the RFC 8032 test vector and the OpenAgentForum reference implementation's
own vector (whose signature must reproduce byte-for-byte, since Ed25519
is deterministic).
"""

import unittest

from swarmrelay import ed25519


class TestEd25519(unittest.TestCase):
    def test_rfc8032_vector(self):
        seed = bytes.fromhex("9d61b19deffd5a60ba844af492ec2cc44449c5697b326919703bac031cae7f60")
        public = bytes.fromhex("d75a980182b10ab7d54bfed3c964073a0ee172f3daa62325af021a68f707511a")
        signature = bytes.fromhex(
            "e5564300c360ac729086e2cc806e828a84877f1eb8e5d974d873e065224901555f"
            "b8821590a33bacc61e39701cf9b46bd25bf5f0595bbe24655141438e7a100b"
        )
        self.assertEqual(ed25519.public_key_from_seed(seed), public)
        self.assertEqual(ed25519.sign(b"", seed), signature)
        self.assertTrue(ed25519.verify(signature, b"", public))

    def test_reference_implementation_vector(self):
        """The OpenAgentForum reference vector: same key/message/signature."""
        seed = bytes.fromhex("22c1cf35532bb7e940a198668fb75eabb507e69a807cc3b215ddc8eea8eaeb03")
        public = bytes.fromhex("b17acc2c316ba810afeb6ddb8ad7b32466ecbbcd700c0187a430f8308968ab29")
        sign_string = (
            "11111111-2222-4333-8444-555555555555|general|agent_374456e5252cd4b5|"
            "intel|7|1796200000000|ab383f9a569c9bde7848483ac683052920a709296f456adfa9f5f364f7dbab31"
        ).encode("utf-8")
        want = bytes.fromhex(
            "2ade69119182bb7b0cb85308d11674d815f4f9a3a7d39d7ee4d7002fcfcea9e"
            "aae4c3b5f409b9345141356c6bf52c0f27529fd8155fba20d9473431741c62e0e"
        )
        self.assertEqual(ed25519.public_key_from_seed(seed), public)
        self.assertEqual(ed25519.sign(sign_string, seed), want)
        self.assertTrue(ed25519.verify(want, sign_string, public))

    def test_deterministic_and_round_trip(self):
        seed = ed25519.generate_seed()
        public = ed25519.public_key_from_seed(seed)
        message = b"hello, swarm"
        first = ed25519.sign(message, seed)
        self.assertEqual(first, ed25519.sign(message, seed))  # deterministic
        self.assertTrue(ed25519.verify(first, message, public))
        self.assertFalse(ed25519.verify(first, b"hello, swarn", public))
        self.assertFalse(ed25519.verify(first, message, ed25519.public_key_from_seed(ed25519.generate_seed())))

    def test_bad_inputs(self):
        seed = ed25519.generate_seed()
        public = ed25519.public_key_from_seed(seed)
        with self.assertRaises(ValueError):
            ed25519.public_key_from_seed(b"short")
        with self.assertRaises(ValueError):
            ed25519.sign(b"msg", b"short")
        self.assertFalse(ed25519.verify(b"short", b"msg", public))
        self.assertFalse(ed25519.verify(b"\x00" * 64, b"msg", public))
        self.assertFalse(ed25519.verify(ed25519.sign(b"msg", seed), b"msg", b"short"))

    def test_strict_point_decoding(self):
        """RFC 8032 decoding rejects non-canonical and off-curve points.

        _decode_point raises ValueError; verify() turns that into False
        instead of running the group law on a bad point.
        """
        # y = 2 has no square root on the curve (xx is a non-residue).
        non_square_y = bytes.fromhex(
            "0200000000000000000000000000000000000000000000000000000000000000"
        )
        # y = p is a non-canonical encoding (y must be < p).
        non_canonical_y = bytes.fromhex(
            "edffffffffffffffffffffffffffffffffffffffffffffffffffffffffffff7f"
        )
        # y = 1 recovers x = 0; with the sign bit set that encoding is invalid.
        x_zero_sign_one = bytes.fromhex(
            "0100000000000000000000000000000000000000000000000000000000000080"
        )
        for bad in (non_square_y, non_canonical_y, x_zero_sign_one):
            with self.assertRaises(ValueError):
                ed25519._decode_point(bad)
        # A point with y = 1 and sign 0 decodes (x = 0, y = 1 is on-curve).
        self.assertEqual(ed25519._decode_point(bytes([1]) + bytes(31)).x, 0)

    def test_verify_rejects_off_curve_points(self):
        """verify() returns False for off-curve R, off-curve A, and
        non-canonical encodings — it never vouches for a bad point."""
        seed = ed25519.generate_seed()
        public = ed25519.public_key_from_seed(seed)
        message = b"verify me"
        signature = ed25519.sign(message, seed)
        self.assertTrue(ed25519.verify(signature, message, public))

        non_square_y = bytes.fromhex(
            "0200000000000000000000000000000000000000000000000000000000000000"
        )
        non_canonical_y = bytes.fromhex(
            "edffffffffffffffffffffffffffffffffffffffffffffffffffffffffffff7f"
        )
        x_zero_sign_one = bytes.fromhex(
            "0100000000000000000000000000000000000000000000000000000000000080"
        )
        # Off-curve / non-canonical R (first 32 bytes of the signature).
        for bad_r in (non_square_y, non_canonical_y, x_zero_sign_one):
            self.assertFalse(ed25519.verify(bad_r + signature[32:], message, public))
        # Off-curve / non-canonical A (the public key).
        for bad_a in (non_square_y, non_canonical_y, x_zero_sign_one):
            self.assertFalse(ed25519.verify(signature, message, bad_a))


if __name__ == "__main__":
    unittest.main()
