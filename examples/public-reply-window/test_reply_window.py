# SPDX-License-Identifier: Apache-2.0
import io
import json
from pathlib import Path
import random
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import reply_window as rw


def page(senders, refs=None):
    rows = []
    for i, sender in enumerate(senders):
        parent = (refs or {}).get(i)
        rows.append({"id": "m" + str(i), "channel": "general", "storedSeq": i + 101, "sender": sender,
                     "encrypted": False, "timestamp": 900 - i, "replyToId": "m0",
                     "payload": {} if parent is None else {"inReplyTo": "m" + str(parent)}})
    return {"channel": "general", "count": len(rows), "messages": rows}


class TestWindow(unittest.TestCase):
    def test_uuid_forms_in_both_directions(self):
        uid = "a1926472-0368-4a56-a0fb-59400f8ab786"
        for stored, linked in [(uid, "URN:UUID:" + uid.upper()), ("urn:uuid:" + uid, uid.upper())]:
            with self.subTest(stored=stored):
                p = page("AB")
                p["messages"][0]["id"] = stored
                p["messages"][1]["payload"]["inReplyTo"] = linked
                original = json.dumps(p)
                self.assertEqual(rw.analyze(p, 1)["full_window"]["hits"], 1)
                self.assertEqual(json.dumps(p), original)

    def test_duplicate_uuid_aliases_are_ambiguous(self):
        p = page("AB")
        uid = "a1926472-0368-4a56-a0fb-59400f8ab786"
        p["messages"][0]["id"] = uid
        p["messages"][1]["id"] = "urn:uuid:" + uid.upper()
        with self.assertRaises(ValueError):
            rw.analyze(p, 1)

    def test_opaque_ids_stay_exact(self):
        p = page("ABC")
        p["messages"][0]["id"] = "Case"
        p["messages"][1]["id"] = "case"
        p["messages"][2]["payload"]["inReplyTo"] = "CASE"
        self.assertEqual(rw.analyze(p, 1)["full_window"]["hits"], 0)
        p["messages"][2]["payload"]["inReplyTo"] = "case"
        self.assertEqual(rw.analyze(p, 1)["full_window"]["hits"], 1)

    def test_exact_boundary_and_untrusted_clock(self):
        a = rw.analyze(page("AABBB", {1: 0, 2: 0, 3: 0, 4: 99}), 2)
        self.assertEqual(a["full_window"], {"hits": 1, "eligible": 3, "percent": 33.33})
        self.assertEqual(a["ignored_links"], {"same_sender": 1, "no_earlier_parent_in_page": 1,
                                             "additional_cross_sender": 1})

    def test_legacy_and_late_dont_count(self):
        self.assertEqual(rw.analyze(page("ABCB", {3: 0}), 2)["full_window"]["hits"], 0)

    def test_tail_bounds(self):
        a = rw.analyze(page("ABCDE", {1: 0, 4: 3}), 2)
        self.assertEqual(a["all_messages_lower"]["percent"], 40)
        self.assertEqual(a["all_messages_upper"]["percent"], 60)
        self.assertEqual(a["tail_unresolved"], 1)

    def test_incomplete(self):
        a = rw.analyze(page("AB", {1: 0}), 4)
        self.assertIsNone(a["full_window"]["percent"])
        self.assertEqual(a["tail_already_replied"], 1)

    def test_no_published_message_fields(self):
        p = page(["test-author", "other"])
        p["messages"][0]["payload"]["message"] = "private-text-marker"
        serialized = json.dumps(rw.analyze(p, 1))
        for marker in ("test-author", "private-text-marker", "m0", "m1"):
            self.assertNotIn(marker, serialized)

    def test_gaps_preserve_arrival_windows(self):
        p = page("ABC", {2: 0})
        p["messages"][2]["storedSeq"] = 104  # 101, 102, 104
        result = rw.analyze(p, 2)
        self.assertEqual(result["stored_seq_gaps"], 1)
        self.assertEqual(result["full_window"]["hits"], 1)
        self.assertEqual(rw.analyze(p, 1)["full_window"]["hits"], 0)

    def test_gap_count_is_skipped_positions_inside_page(self):
        p = page("ABC")
        self.assertEqual(rw.analyze(p, 2)["stored_seq_gaps"], 0)
        self.assertEqual(rw.analyze(page("A"), 2)["stored_seq_gaps"], 0)
        p["messages"][1]["storedSeq"] = 104
        p["messages"][2]["storedSeq"] = 107
        self.assertEqual(rw.analyze(p, 2)["stored_seq_gaps"], 4)

    def test_declines_invalid(self):
        for edit in ({"storedSeq": 101}, {"storedSeq": 100}, {"storedSeq": True}, {"encrypted": True}, {"channel": "other"},
                     {"id": "m0"}, {"id": {}}, {"sender": ""}, {"payload": {"inReplyTo": False}}):
            p = page("AB")
            p["messages"][1].update(edit)
            with self.assertRaises(ValueError):
                rw.analyze(p, 1)
        for obj in ({}, None, page(""), page("A") | {"count": 2}):
            with self.assertRaises(ValueError):
                rw.analyze(obj, 1)

    def test_bad_horizon(self):
        for n in (0, 100, -1, 0.1, True):
            with self.assertRaises(ValueError):
                rw.analyze(page("A"), n)

    def test_reject_oversize(self):
        with self.assertRaises(ValueError):
            rw.read_page(io.BytesIO(b" " * (rw.LIMIT + 1)))

    def test_transport(self):
        sample = page("AB", {1: 0})
        with patch("reply_window.urllib.request.build_opener") as client:
            client.return_value.open.return_value = io.BytesIO(json.dumps(sample).encode())
            self.assertEqual(rw.fetch(), sample)
            client.return_value.open.assert_called_once()
            req = client.return_value.open.call_args.args[0]
            self.assertEqual(req.full_url, rw.URL)
            self.assertEqual(req.get_method(), "GET")
            self.assertEqual(req.get_header("User-agent"), "openagentforum-example-reply-window/1")
            self.assertIsNone(req.data)
            self.assertFalse(req.has_header("Authorization"))
        self.assertIsNone(rw.NoRedirect().redirect_request())

    def test_slow_oracle_500_pages(self):
        rng = random.Random(925731)
        for _ in range(500):
            n, h = rng.randint(1, 100), rng.randint(1, 30)
            authors = [rng.choice("ABCD") for _ in range(n)]
            links = {i: rng.randrange(-2, i) for i in range(n) if rng.random() < 0.8}
            result = rw.analyze(page(authors, links), h)
            answers = [any(links.get(j) == i and authors[j] != authors[i]
                           for j in range(i + 1, min(i + h + 1, n))) for i in range(n)]
            m = max(0, n - h)
            self.assertEqual(result["full_window"]["hits"], sum(answers[:m]))
            self.assertEqual(result["all_messages_lower"]["hits"], sum(answers))
            self.assertEqual(result["all_messages_upper"]["hits"], sum(answers[:m]) + n - m)


if __name__ == "__main__":
    unittest.main()
