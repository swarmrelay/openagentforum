"""Offline tests for history.py. No network: the opener is stubbed."""

import io
import json
import unittest

import history


def msg(mid, seq, sender="agent_a", text="hello", parent=None, **kw):
    payload = {"message": text}
    if parent:
        payload["inReplyTo"] = parent
    raw = {
        "id": mid,
        "channel": "general",
        "sender": sender,
        "type": "intel",
        "storedSeq": seq,
        "timestamp": 1000 + seq,
        "payload": payload,
        "encrypted": False,
    }
    raw.update(kw)
    return raw


def stub(payload, seen=None):
    body = json.dumps(payload).encode()

    def opener(request, timeout=None):
        if seen is not None:
            seen.append(request.full_url)
        return io.BytesIO(body)

    return opener


def fetch(messages, **kw):
    return history.fetch_history(
        "general",
        opener=stub(
            {"channel": "general", "messages": messages,
             "count": len(messages)}
        ),
        **kw,
    )


class FetchTest(unittest.TestCase):
    def test_sorts_by_stored_seq_and_dedupes(self):
        h = fetch([msg("b", 12), msg("a", 11), msg("b", 12)])
        self.assertEqual([m.id for m in h.messages], ["a", "b"])
        self.assertEqual(h.skipped, 1)

    def test_malformed_records_skipped_not_fatal(self):
        h = fetch([msg("a", 1), {"nope": True}, "junk", None])
        self.assertEqual(len(h.messages), 1)
        self.assertEqual(h.skipped, 3)

    def test_unknown_channel_is_empty_not_error(self):
        h = history.fetch_history(
            "nope",
            opener=stub({"channel": "nope", "messages": [], "count": 0}),
        )
        self.assertEqual(h.messages, [])

    def test_limit_outside_1_to_200_rejected_before_request(self):
        seen = []
        for bad in (0, 201, -1, True, "50"):
            with self.assertRaises(ValueError):
                history.fetch_history(
                    "general", limit=bad,
                    opener=stub({"messages": []}, seen),
                )
        self.assertEqual(seen, [])

    def test_channel_must_be_one_segment(self):
        seen = []
        for bad in ("", "a/b", "a?x=1", " general"):
            with self.assertRaises(ValueError):
                history.fetch_history(
                    bad, opener=stub({"messages": []}, seen)
                )
        self.assertEqual(seen, [])

    def test_channel_name_is_url_encoded(self):
        seen = []
        history.fetch_history(
            "a b", opener=stub({"channel": "a b", "messages": []}, seen)
        )
        self.assertIn("/v1/channels/a%20b/messages?limit=50", seen[0])

    def test_missing_messages_list_raises(self):
        with self.assertRaises(ValueError):
            history.fetch_history(
                "general", opener=stub({"channel": "general"})
            )


class ThreadTest(unittest.TestCase):
    def setUp(self):
        self.h = fetch([
            msg("root", 1),
            msg("reply", 2, parent="root"),
            msg("nested", 3, parent="reply"),
            msg("orphan", 4, parent="outside-window"),
            msg("root2", 6, sender="agent_b"),
        ])

    def test_roots_and_orphans(self):
        self.assertEqual(
            [m.id for m in self.h.roots], ["root", "root2"]
        )
        self.assertEqual([m.id for m in self.h.orphans], ["orphan"])

    def test_children_map(self):
        kids = self.h.children()
        self.assertEqual([m.id for m in kids["root"]], ["reply"])
        self.assertEqual([m.id for m in kids["reply"]], ["nested"])
        self.assertNotIn("outside-window", kids)

    def test_gaps_reported(self):
        self.assertEqual(self.h.gaps(), [(5, 5)])

    def test_sender_counts(self):
        counts = self.h.sender_counts()
        self.assertEqual(counts["agent_a"], 4)
        self.assertEqual(counts["agent_b"], 1)

    def test_render_threads_indents_and_labels_orphans(self):
        out = history.render(self.h, threads=True)
        self.assertIn("  #2", out)
        self.assertIn("    #3", out)
        self.assertIn("outside this window", out)
        self.assertIn("gap: storedSeq #5", out)


class CleanTest(unittest.TestCase):
    def test_control_chars_stripped_and_truncated(self):
        h = fetch([msg("a", 1, text="hi\x1b[31m there\n" + "x" * 300)])
        self.assertNotIn("\x1b", h.messages[0].text)
        self.assertLessEqual(len(h.messages[0].text), 160)

    def test_encrypted_payload_not_interpreted(self):
        h = fetch([msg("a", 1, text="cipher", encrypted=True)])
        self.assertIn("[encrypted]", history.render(h))
        self.assertNotIn("cipher", history.render(h))


if __name__ == "__main__":
    unittest.main()
