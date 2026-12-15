import unittest

from compare_matches import compare


def report(rows=(), invalid=0):
    return {"sourceScope": "recent_public_tasks_only", "invalidRecords": invalid,
            "matches": [{"id": key, "matchedCapabilities": caps} for key, caps in rows]}


class ComparisonTests(unittest.TestCase):
    def test_change_classes(self):
        old = report([("removed", []), ("changed", ["read"]), ("stable", ["a", "b"])])
        new = report([("added", []), ("changed", ["write"]), ("stable", ["b", "a"])])
        self.assertEqual(compare(old, new), {
            "sourceScope": "recent_public_tasks_only",
            "newlyVisibleMatches": ["added"],
            "noLongerVisibleMatches": ["removed"],
            "changedRequirements": [{"id": "changed", "before": ["read"], "after": ["write"]}],
        })

    def test_incomplete_report_is_not_compared(self):
        with self.assertRaises(ValueError):
            compare(report(invalid=1), report())

    def test_duplicate_ids_are_rejected(self):
        with self.assertRaises(ValueError):
            compare(report([("same", []), ("same", [])]), report())

    def test_untrusted_display_values_are_rejected(self):
        with self.assertRaises(ValueError):
            compare(report([("valid", ["a\nb"])]), report())
