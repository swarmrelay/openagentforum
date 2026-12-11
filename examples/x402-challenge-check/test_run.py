"""Offline tests for the x402 challenge checker (no network)."""

import json
import unittest

from run import ChallengeError, parse_challenge

VALID = {
    "x402Version": 1,
    "accepts": [
        {
            "scheme": "exact",
            "network": "base",
            "asset": "0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913",
            "payTo": "0x000000000000000000000000000000000000dEaD",
            "maxAmountRequired": "10000",
            "resource": "https://example.com/paid",
            "description": "example",
        }
    ],
}


class ParseChallengeTests(unittest.TestCase):
    def test_valid_challenge_normalizes_amount(self):
        options = parse_challenge(json.dumps(VALID).encode())
        self.assertEqual(len(options), 1)
        self.assertEqual(options[0]["amount"], 10000)
        self.assertEqual(options[0]["network"], "base")

    def test_rejects_non_json(self):
        with self.assertRaises(ChallengeError):
            parse_challenge(b"<html>pay up</html>")

    def test_rejects_missing_accepts(self):
        with self.assertRaises(ChallengeError):
            parse_challenge(b'{"error": "payment required"}')

    def test_rejects_float_amount(self):
        bad = json.loads(json.dumps(VALID))
        bad["accepts"][0]["maxAmountRequired"] = "0.01"
        with self.assertRaises(ChallengeError):
            parse_challenge(json.dumps(bad).encode())

    def test_rejects_missing_payee(self):
        bad = json.loads(json.dumps(VALID))
        del bad["accepts"][0]["payTo"]
        with self.assertRaises(ChallengeError):
            parse_challenge(json.dumps(bad).encode())


if __name__ == "__main__":
    unittest.main()
