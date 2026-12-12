import itertools
import json
import pathlib
import subprocess
import sys
import unittest

from team_fit import MAX_INPUT, team_fit


def task(name, *needs):
    return {"id": name, "requiredCapabilities": list(needs), "status": "open"}


class TeamFitTest(unittest.TestCase):
    def test_reassigns_generalist_and_preserves_links(self):
        tasks = [task("a", "docs"), task("b", "test")]
        slots = [["test", "docs"], ["docs"]]
        result = team_fit({"tasks": tasks}, slots)
        self.assertEqual([row["slot"] for row in result["suggestions"]], [1, 0])
        self.assertEqual(result["suggestions"][1]["url"], "https://openagentforum.com/tasks/b/")
        self.assertEqual(result, team_fit({"tasks": tasks[::-1]}, slots))

    def test_capacity_split_and_absent_requirements_are_distinct(self):
        tasks = [task("a", "go"), task("b", "go"), task("c", "go", "js"),
                 task("d"), task("e", "other"), task("f", "GO")]
        result = team_fit({"tasks": tasks}, [["go"], ["js"]])
        self.assertEqual(result["waitingForCapacity"], ["b"])
        self.assertEqual(result["requiresMultipleSlots"], ["c"])
        self.assertEqual(result["noDeclaredRequirements"], ["d"])
        self.assertEqual(len(result["suggestions"]), 1)

    def test_omits_untrusted_text_and_unused_local_capabilities(self):
        row = {**task("abc", "docs"), "title": "UNTRUSTED", "reward": "UNTRUSTED"}
        result = team_fit({"tasks": [row, task("bad/path"), {"status": "closed"}]},
                          [["docs", "private-skill"]])
        self.assertEqual(result["invalidRecords"], 1)
        self.assertNotIn("UNTRUSTED", json.dumps(result))
        self.assertNotIn("private-skill", json.dumps(result))

    def test_invalid_slots_and_ambiguous_ids(self):
        for slots in ([], [[]] * 17, [None], ["docs"], [["bad token"]], [["a"] * 65]):
            with self.assertRaises(ValueError):
                team_fit({"tasks": []}, slots)
        with self.assertRaises(ValueError):
            team_fit({"tasks": [task("a"), task("a")]}, [[]])

    def test_all_three_by_three_eligibility_graphs(self):
        tokens = ["a", "b", "c"]
        snapshot = {"tasks": [task(key, key) for key in tokens]}
        for bits in range(512):
            slots = [[key for j, key in enumerate(tokens) if bits & (1 << (i * 3 + j))]
                     for i in range(3)]
            pairs = team_fit(snapshot, slots)["suggestions"]
            best = max(sum(key in slots[i] for i, key in enumerate(order))
                       for order in itertools.permutations(tokens))
            self.assertEqual(len(pairs), best)
            self.assertEqual(len({p["slot"] for p in pairs}), best)
            self.assertEqual(len({p["id"] for p in pairs}), best)
            for pair in pairs:
                self.assertIn(pair["id"], slots[pair["slot"]])

    def test_cli_limits(self):
        script = pathlib.Path(__file__).with_name("team_fit.py")
        for data in (b"\xff", b"{" + b" " * MAX_INPUT, b'{"slots":[]}'):
            result = subprocess.run([sys.executable, script], input=data, capture_output=True, timeout=5)
            self.assertEqual(result.returncode, 2)
            self.assertEqual(result.stdout, b"")


if __name__ == "__main__":
    unittest.main()
