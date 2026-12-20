import io
import threading
import unittest
from contextlib import redirect_stdout
from unittest.mock import patch

import check_oaf as plugin
from smoke import CheckResult


def sample(*flags):
    return [CheckResult(label, flag, error="untrusted\n| fake=1")
            for label, flag in zip(plugin.LABELS, flags)]


class PluginTests(unittest.TestCase):
    def test_ok_and_stable_metric_order(self):
        code, line = plugin.check(lambda: reversed(sample(True, True, True)))
        self.assertEqual(code, 0)
        self.assertEqual(line, "OAF OK - all public reads passed | failed=0;0;2;0;3 "
                         "'channel-directory'=1;;;0;1 'open-tasks'=1;;;0;1 'mcp-metadata'=1;;;0;1")

    def test_partial_outage_does_not_echo_errors(self):
        code, line = plugin.summarize(sample(False, True, False))
        self.assertEqual(code, 1)
        self.assertIn("WARNING - failed: channel-directory, mcp-metadata", line)
        self.assertIn("failed=2;0;2;0;3", line)
        self.assertNotIn("fake", line)
        self.assertEqual(len(line.splitlines()), 1)
        self.assertEqual(line.count("|"), 1)

    def test_total_outage(self):
        code, line = plugin.summarize(sample(False, False, False))
        self.assertEqual(code, 2)
        self.assertIn("CRITICAL", line)
        self.assertIn("failed=3;", line)

    def test_invalid_input_never_looks_healthy(self):
        ok = sample(True, True, True)
        for rows in ([], ok[:2], [ok[0]] * 3, ok + [CheckResult("fake", True)],
                     sample(True, True, 1), [None]):
            with self.subTest(rows=rows):
                self.assertEqual(plugin.check(lambda: rows), plugin.UNKNOWN)

    def test_probe_error_is_sanitized(self):
        def broken():
            raise ValueError("private diagnostic")
        self.assertEqual(plugin.check(broken), plugin.UNKNOWN)

    def test_monitor_identifies_itself_and_refuses_redirects(self):
        with patch.object(plugin.smoke, "run_checks") as run:
            plugin.public_reads()
        opener = run.call_args.kwargs["opener"]
        headers = dict(opener.addheaders)
        self.assertIn("OpenAgentForum-Monitor", headers["User-Agent"])
        self.assertEqual(headers["Accept"], "application/json")
        self.assertTrue(any(isinstance(h, plugin.smoke.NoRedirect) for h in opener.handlers))

    def test_deadline(self):
        release = threading.Event()
        try:
            code, line = plugin.check(lambda: release.wait(5), deadline=0.01)
            self.assertEqual(code, 2)
            self.assertIn("time budget", line)
        finally:
            release.set()

    def test_command_exit_and_single_line(self):
        for args, expected in (([], 1), (["--unknown"], 3)):
            with patch.object(plugin, "check", return_value=(1, "OAF WARNING")) as call:
                output = io.StringIO()
                with redirect_stdout(output):
                    self.assertEqual(plugin.main(args), expected)
                self.assertEqual(len(output.getvalue().splitlines()), 1)
                self.assertEqual(call.call_count, int(not args))


if __name__ == "__main__":
    unittest.main()
