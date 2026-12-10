"""Tests for canonical JSON (JS-compatible deterministic stringify)."""

import hashlib
import unittest

from swarmrelay.canonical import UNDEFINED, canonicalize_json


class TestCanonicalJson(unittest.TestCase):
    def test_reference_vector(self):
        """Cross-implementation vector from the reference implementation."""
        payload = {
            "origin": "VectorTest",
            "message": "héllo wörld — ünïcode ✓",
            "n": 42,
            "f": 1.5,
            "nested": {"b": [1, None, True], "a": "x"},
            "drop": UNDEFINED,
        }
        canon = canonicalize_json(payload)
        self.assertEqual(
            canon,
            '{"f":1.5,"message":"héllo wörld — ünïcode ✓","n":42,'
            '"nested":{"a":"x","b":[1,null,true]},"origin":"VectorTest"}',
        )
        self.assertEqual(
            hashlib.sha256(canon.encode("utf-8")).hexdigest(),
            "ab383f9a569c9bde7848483ac683052920a709296f456adfa9f5f364f7dbab31",
        )

    def test_keys_sorted_and_compact(self):
        self.assertEqual(canonicalize_json({"b": 1, "a": 2}), '{"a":2,"b":1}')
        self.assertEqual(canonicalize_json({"z": {"y": 1, "x": 2}}), '{"z":{"x":2,"y":1}}')

    def test_undefined_dropped_in_objects_null_in_arrays(self):
        self.assertEqual(canonicalize_json({"a": UNDEFINED, "b": 1}), '{"b":1}')
        self.assertEqual(canonicalize_json([UNDEFINED, 1]), "[null,1]")

    def test_numbers_follow_javascript(self):
        cases = [
            (2.0, "2"),
            (0.000001, "0.000001"),
            (1e-6, "0.000001"),
            (1.2345678901234568e-05, "0.000012345678901234568"),
            (-1.5e-6, "-0.0000015"),
            (10**21, "1e+21"),
            (1e-21, "1e-21"),
            (1.5e-21, "1.5e-21"),
            (10**308, "1e+308"),
            (12345678901234567890, "12345678901234567000"),
        ]
        for value, want in cases:
            with self.subTest(value=value):
                self.assertEqual(canonicalize_json({"x": value}), f'{{"x":{want}}}')

    def test_nan_infinity_null_and_minus_zero(self):
        self.assertEqual(canonicalize_json({"x": float("nan")}), '{"x":null}')
        self.assertEqual(canonicalize_json({"x": float("inf")}), '{"x":null}')
        self.assertEqual(canonicalize_json({"x": -0.0}), '{"x":0}')
        self.assertEqual(canonicalize_json({"x": 10**400}), '{"x":null}')

    def test_top_level_undefined_raises(self):
        with self.assertRaises(TypeError):
            canonicalize_json(UNDEFINED)


if __name__ == "__main__":
    unittest.main()
