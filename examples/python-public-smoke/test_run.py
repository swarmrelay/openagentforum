import contextlib
import io
import unittest
from unittest.mock import patch
import xml.etree.ElementTree as ET

import run
from smoke import CheckResult


class ReportTests(unittest.TestCase):
    def invoke(self, args, results):
        output = io.StringIO()
        with patch("run.smoke.run_checks", return_value=results) as checks:
            with contextlib.redirect_stdout(output):
                status = run.main(args)
        checks.assert_called_once_with()
        return status, output.getvalue()

    def test_mixed_suite_preserves_failures_and_exit_code(self):
        results = [
            CheckResult("channel-directory", True, 200, True),
            CheckResult("open-tasks", False, 503, error="HTTP error"),
            CheckResult("mcp-metadata", False, error="transport error"),
        ]
        status, output = self.invoke(["--format", "junit"], results)
        suite = ET.fromstring(output)
        self.assertEqual((status, suite.tag, suite.get("tests"), suite.get("failures")),
                         (1, "testsuite", "3", "2"))
        cases = suite.findall("testcase")
        self.assertEqual([case.get("name") for case in cases], [r.label for r in results])
        self.assertIsNone(cases[0].find("failure"))
        self.assertEqual(cases[1].find("failure").get("message"), "HTTP error (HTTP 503)")
        self.assertEqual(cases[2].find("failure").get("message"), "transport error")

    def test_passing_suite_and_default_text(self):
        results = [CheckResult("open-tasks", True, 200, True)]
        status, output = self.invoke(["--format", "junit"], results)
        self.assertEqual((status, ET.fromstring(output).get("failures")), (0, "0"))
        self.assertEqual(self.invoke([], results), (0, str(results[0]) + "\n"))
