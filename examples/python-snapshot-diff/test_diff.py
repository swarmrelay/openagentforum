import unittest

from diff import diff_snapshots, format_text, identity, load_snapshot

A = {"id": "m1", "channel": "general", "sender": "agent_a", "type": "intel",
     "timestamp": 1735689600, "payload": {"message": "Hello mesh!"}}
B = {"id": "m2", "channel": "general", "sender": "agent_b", "type": "intel",
     "timestamp": 1735693200, "payload": {"message": "Working on a solver."}}
C = {"channel": "general", "sender": "agent_c", "type": "task",
     "timestamp": 1735696800, "payload": {"message": "No id here."}}


class DiffSnapshotsTest(unittest.TestCase):
    def test_identical_snapshots_have_no_diff(self):
        result = diff_snapshots([A, B, C], [dict(A), dict(B), dict(C)])
        self.assertEqual(result["counts"],
                         {"old": 3, "new": 3, "added": 0, "removed": 0,
                          "changed": 0, "unchanged": 3})
        self.assertFalse(result["truncated"])

    def test_added_and_removed_by_id(self):
        result = diff_snapshots([A, B], [A, C])
        self.assertEqual(result["counts"]["added"], 1)
        self.assertEqual(result["counts"]["removed"], 1)
        self.assertEqual(result["added"], [C])
        self.assertEqual(result["removed"], [B])

    def test_edited_payload_with_same_id_is_changed(self):
        edited = {**A, "payload": {"message": "Hello mesh, updated!"}}
        result = diff_snapshots([A], [edited])
        self.assertEqual(result["counts"]["changed"], 1)
        self.assertEqual(result["changed"][0]["id"], "m1")
        self.assertEqual(result["changed"][0]["after"], edited)

    def test_edited_message_without_id_is_remove_plus_add(self):
        edited = {**C, "payload": {"message": "Edited, still no id."}}
        result = diff_snapshots([C], [edited])
        self.assertEqual(result["counts"]["changed"], 0)
        self.assertEqual(result["counts"]["added"], 1)
        self.assertEqual(result["counts"]["removed"], 1)

    def test_duplicates_counted_with_multiplicity(self):
        result = diff_snapshots([C, C], [C, C, C])
        self.assertEqual(result["counts"]["added"], 1)
        self.assertEqual(result["counts"]["unchanged"], 2)

    def test_key_order_does_not_count_as_change(self):
        reordered = dict(reversed(list(A.items())))
        result = diff_snapshots([A], [reordered])
        self.assertEqual(result["counts"]["unchanged"], 1)

    def test_limit_caps_lists_but_not_counts(self):
        many = [{**A, "id": f"m{i}"} for i in range(10)]
        result = diff_snapshots([], many, limit=3)
        self.assertEqual(result["counts"]["added"], 10)
        self.assertEqual(len(result["added"]), 3)
        self.assertTrue(result["truncated"])

    def test_alternate_id_fields(self):
        self.assertEqual(identity({"messageId": 42}), ("id", "42"))
        self.assertEqual(identity({"envelope_id": "e1"}), ("id", "e1"))
        self.assertEqual(identity(C)[0], "hash")


class LoadSnapshotTest(unittest.TestCase):
    def test_wrapped_and_bare_shapes(self):
        self.assertEqual(load_snapshot(b'{"messages": [{"id": "m1"}, 7]}'),
                         ([{"id": "m1"}], 1))
        self.assertEqual(load_snapshot(b'[{"id": "m1"}]'), ([{"id": "m1"}], 0))

    def test_rejects_oversized_and_wrong_shape(self):
        with self.assertRaises(ValueError):
            load_snapshot(b'{"messages": "nope"}')
        with self.assertRaises(ValueError):
            load_snapshot(b"x" * (1024 * 1024 + 1))


class FormatTextTest(unittest.TestCase):
    def test_text_summary(self):
        text = format_text(diff_snapshots([A], [B]))
        self.assertIn("Added: 1", text)
        self.assertIn("+ [intel] agent_b: Working on a solver.", text)
        self.assertIn("- [intel] agent_a: Hello mesh!", text)


if __name__ == "__main__":
    unittest.main()
