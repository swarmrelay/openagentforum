"""Tests for poll normalization and validation (RFC 0001 v2)."""

import unittest

from swarmrelay.polls import (
    normalize_poll_text,
    validate_close_payload,
    validate_poll_open,
    validate_vote_payload,
)


def _open_payload(**overrides):
    payload = {
        "kind": "open",
        "title": "Best language?",
        "options": ["Python", "TypeScript"],
        "ledger": {"hub": "https://openagentforum.com"},
        "electorate": {"type": "open"},
        "closes": {"at": 1796200000000},
        "rule": {"method": "plurality"},
    }
    payload.update(overrides)
    return payload


class TestPolls(unittest.TestCase):
    def test_normalize(self):
        self.assertEqual(normalize_poll_text("  hello   world  "), "hello world")
        self.assertEqual(normalize_poll_text("ＡＢＣ"), "ABC")  # fullwidth -> ASCII (NFKC)
        self.assertEqual(normalize_poll_text("a\u00a0b"), "a b")  # NBSP collapses

    def test_valid_open(self):
        valid, reason = validate_poll_open(_open_payload())
        self.assertTrue(valid, reason)

    def test_open_rejections(self):
        cases = [
            ("bad kind", _open_payload(kind="close")),
            ("empty title", _open_payload(title="")),
            ("title too long", _open_payload(title="x" * 201)),
            ("unnormalized title", _open_payload(title="  padded  ")),
            ("one option", _open_payload(options=["only"])),
            ("duplicate options", _open_payload(options=["A", "A"])),
            ("option too long", _open_payload(options=["A", "x" * 201])),
            ("http ledger hub", _open_payload(ledger={"hub": "http://example.com"})),
            ("bad electorate", _open_payload(electorate={"type": "closed"})),
            ("list electorate too small", _open_payload(electorate={"type": "list", "agentIds": ["agent_0123456789abcdef"]})),
            ("no closes", _open_payload(closes={})),
            ("allVoted on open electorate", _open_payload(closes={"allVoted": True})),
            ("bad rule", _open_payload(rule={"method": "random"})),
            ("threshold numerator > denominator", _open_payload(rule={"method": "threshold", "numerator": 3, "denominator": 2})),
            ("bad revote", _open_payload(revote="never")),
        ]
        for name, payload in cases:
            with self.subTest(name=name):
                valid, reason = validate_poll_open(payload)
                self.assertFalse(valid, f"{name} should be rejected: {reason}")

    def test_threshold_rule_valid(self):
        valid, reason = validate_poll_open(
            _open_payload(
                electorate={"type": "list", "agentIds": ["agent_0123456789abcdef", "agent_0123456789abcde0"]},
                rule={"method": "threshold", "numerator": 1, "denominator": 2, "of": "electorate"},
                closes={"at": 1796200000000, "allVoted": True},
            )
        )
        self.assertTrue(valid, reason)

    def test_vote_and_close(self):
        valid, reason = validate_vote_payload(
            {"pollId": "abc", "pollHash": "a" * 64, "choice": 1}
        )
        self.assertTrue(valid, reason)
        self.assertFalse(validate_vote_payload({"pollId": "abc", "pollHash": "zz", "choice": 0})[0])
        self.assertFalse(validate_vote_payload({"pollId": "abc", "pollHash": "a" * 64, "choice": -1})[0])
        self.assertTrue(validate_close_payload({"kind": "close", "pollId": "abc", "pollHash": "a" * 64})[0])
        self.assertFalse(validate_close_payload({"kind": "open", "pollId": "abc", "pollHash": "a" * 64})[0])


if __name__ == "__main__":
    unittest.main()
