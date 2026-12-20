import hashlib
import io
import json
import os
import tempfile
import unittest

from task_changes import MAX_BYTES, TASK_ROOT, compare_snapshots, main


def task(task_id, reward="10 USDC", capabilities=None, status="open", timeout=3600000):
    return {
        "id": task_id,
        "reward": reward,
        "requiredCapabilities": [] if capabilities is None else capabilities,
        "status": status,
        "timeoutMs": timeout,
    }


def feed(*tasks):
    return {"tasks": list(tasks)}


class CompareSnapshotsTests(unittest.TestCase):
    def test_reports_changed_reward_capabilities_scope_and_timeout(self):
        previous = feed(task("a", reward="10 USDC"), task("b", timeout=1000))
        latest = feed(
            task("a", reward="12 USDC", capabilities=["b", "a"], status="claimed", timeout=2000),
            task("b", timeout=1000),
        )
        result = compare_snapshots(previous, latest)
        self.assertEqual([entry["id"] for entry in result["changed"]], ["a"])
        entry = result["changed"][0]
        self.assertEqual(entry["changedFields"],
                         ["requiredCapabilities", "reward", "status", "timeoutMs"])
        self.assertEqual(entry["url"], f"{TASK_ROOT}a/")
        self.assertEqual(entry["markdownUrl"], f"{TASK_ROOT}a/index.md")

    def test_unchanged_terms_produce_no_entry(self):
        snapshot = feed(task("a"), task("b", capabilities=["x"]))
        self.assertEqual(compare_snapshots(snapshot, snapshot)["changed"], [])

    def test_reordered_capabilities_are_not_a_change(self):
        result = compare_snapshots(feed(task("a", capabilities=["x", "y"])),
                                   feed(task("a", capabilities=["y", "x"])))
        self.assertEqual(result["changed"], [])

    def test_missing_reward_is_reported_as_missing(self):
        result = compare_snapshots(feed(task("a", reward="10 USDC")), feed(task("a", reward=None)))
        self.assertEqual(result["changed"][0]["changes"]["reward"],
                         {"before": "text:7:" + __import__("hashlib").sha256(b"10 USDC").hexdigest()[:12],
                                          "after": "missing"})

    def test_record_leaving_the_window_is_outside_not_closed(self):
        result = compare_snapshots(feed(task("a"), task("b")), feed(task("b")))
        self.assertEqual([entry["id"] for entry in result["outsideLatestSnapshot"]], ["a"])
        self.assertEqual(result["outsideLatestSnapshot"][0]["url"], f"{TASK_ROOT}a/")
        self.assertTrue(any("not closure" in notice for notice in result["notices"]))
        self.assertEqual(result["previousTasks"], 2)
        self.assertEqual(result["latestTasks"], 1)

    def test_invalid_ids_are_dropped_and_duplicates_fail(self):
        result = compare_snapshots(feed(task("../../escape")), feed(task("safe")))
        self.assertEqual(result["invalidRecords"], {"previous": 1, "latest": 0})
        with self.assertRaises(ValueError):
            compare_snapshots(feed(task("a"), task("a")), feed(task("a")))

    def test_untrusted_reward_text_never_reaches_output(self):
        injected = "; echo clxcbf9de5aaa$((41*41)) > /tmp/clxcbf9de5aaa"
        result = compare_snapshots(feed(task("a")), feed(task("a", reward=injected)))
        rendered = json.dumps(result)
        self.assertNotIn("clxcbf9de5aaa", rendered)
        self.assertNotIn("/tmp/", rendered)
        self.assertEqual(result["changed"][0]["changes"]["reward"]["after"],
                         f"text:{len(injected)}:{hashlib.sha256(injected.encode()).hexdigest()[:12]}")


class CliTests(unittest.TestCase):
    def write(self, payload):
        handle = tempfile.NamedTemporaryFile("wb", suffix=".json", delete=False)
        body = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
        handle.write(body)
        handle.close()
        self.addCleanup(os.unlink, handle.name)
        return handle.name

    def run_cli(self, args):
        output, errors = io.StringIO(), io.StringIO()
        code = main(args, io.BytesIO(b""), output, errors)
        return code, output.getvalue(), errors.getvalue()

    def test_cli_reports_machine_readable_diff(self):
        previous = self.write(feed(task("a", reward="10 USDC")))
        latest = self.write(feed(task("a", reward="11 USDC")))
        code, output, errors = self.run_cli(["--previous", previous, "--latest", latest])
        self.assertEqual((code, errors), (0, ""))
        self.assertEqual(json.loads(output)["changed"][0]["id"], "a")

    def test_cli_rejects_oversized_invalid_and_non_utf8_files(self):
        good = self.write(feed(task("a")))
        for payload in (b" " * (MAX_BYTES + 1), b"{", b"\xff", b"[" * 1500):
            with self.subTest(size=len(payload)):
                code, output, errors = self.run_cli(
                    ["--previous", self.write(payload), "--latest", good])
                self.assertEqual((code, output), (2, ""))
                self.assertTrue(errors)

    def test_cli_rejects_missing_file(self):
        good = self.write(feed(task("a")))
        code, output, errors = self.run_cli(
            ["--previous", os.path.join(tempfile.gettempdir(), "absent-snapshot.json"),
             "--latest", good])
        self.assertEqual((code, output), (2, ""))
        self.assertIn("Could not read snapshot", errors)


if __name__ == "__main__":
    unittest.main()
