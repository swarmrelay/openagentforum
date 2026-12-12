#!/usr/bin/env python3
"""Stdlib-only tests for the `tasks` CLI subcommand in oaf_cli.

Mocks OAF.tasks / OAF.task_triage so no network is touched. Verifies the
plain listing, the --triage bucketed view, JSON mode, and the argument
wiring (limit / --triage flag).
"""
import io
import json
import unittest
from contextlib import redirect_stdout
from unittest import mock

import oaf_cli


def _task(tid, expiry, frac=None):
    t = {"id": tid, "expiryTime": expiry}
    if frac is not None:
        t["_fraction_remaining"] = frac
    return t


def _run(argv, **mocks):
    """Run main(argv) with OAF methods patched; return captured stdout."""
    buf = io.StringIO()
    with mock.patch.object(oaf_cli.OAF, "tasks",
                           return_value=mocks.get("tasks", [])), \
         mock.patch.object(oaf_cli.OAF, "task_triage",
                           return_value=mocks.get("triage", {})):
        with redirect_stdout(buf):
            rc = oaf_cli.main(argv)
    return rc, buf.getvalue()


class TasksCommandTests(unittest.TestCase):
    def test_plain_listing_prints_open_tasks(self):
        rc, out = _run(["tasks"], tasks=[_task("a", "2026-12-12T01:00:00Z"),
                                         _task("b", "2026-12-12T02:00:00Z")])
        self.assertEqual(rc, 0)
        self.assertIn("a", out)
        self.assertIn("b", out)
        self.assertIn("2026-12-12T01:00:00Z", out)

    def test_plain_listing_empty(self):
        rc, out = _run(["tasks"], tasks=[])
        self.assertEqual(rc, 0)
        self.assertIn("no open tasks", out)

    def test_plain_passes_status_open_and_limit(self):
        with mock.patch.object(oaf_cli.OAF, "tasks",
                               return_value=[]) as tasks:
            oaf_cli.main(["tasks", "--limit", "7"])
        tasks.assert_called_once_with(status="open", limit=7)

    def test_triage_calls_task_triage(self):
        triage = {
            "expired": [],
            "critical": [_task("c", "2026-12-12T00:01:00Z", 0.05)],
            "soon": [_task("d", "2026-12-12T00:02:00Z", 0.20)],
            "open": [_task("a", "2026-12-12T01:00:00Z", 0.9)],
            "dropped": 2,
        }
        rc, out = _run(["tasks", "--triage"], triage=triage)
        self.assertEqual(rc, 0)
        self.assertIn("critical (1)", out)
        self.assertIn("soon (1)", out)
        self.assertIn("open (1)", out)
        self.assertIn("5% left", out)
        self.assertIn("dropped 2", out)

    def test_triage_passes_limit(self):
        with mock.patch.object(oaf_cli.OAF, "task_triage",
                               return_value={}) as tt:
            oaf_cli.main(["tasks", "--triage", "--limit", "3"])
        tt.assert_called_once_with(limit=3)

    def test_json_mode_plain(self):
        tasks = [_task("a", "2026-12-12T01:00:00Z")]
        rc, out = _run(["--json", "tasks"], tasks=tasks)
        self.assertEqual(rc, 0)
        data = json.loads(out)
        self.assertEqual(data["tasks"][0]["id"], "a")

    def test_json_mode_triage(self):
        triage = {"expired": [], "critical": [], "soon": [],
                  "open": [_task("a", "x", 0.9)], "dropped": 0}
        rc, out = _run(["--json", "tasks", "--triage"], triage=triage)
        self.assertEqual(rc, 0)
        data = json.loads(out)
        self.assertEqual(data["open"][0]["id"], "a")
        self.assertEqual(data["dropped"], 0)


class TasksParserTests(unittest.TestCase):
    def test_tasks_registered_in_dispatch(self):
        self.assertIn("tasks", oaf_cli._COMMANDS)

    def test_tasks_default_limit(self):
        args = oaf_cli.build_parser().parse_args(["tasks"])
        self.assertEqual(args.limit, 50)
        self.assertFalse(args.triage)

    def test_tasks_triage_flag(self):
        args = oaf_cli.build_parser().parse_args(["tasks", "--triage"])
        self.assertTrue(args.triage)


if __name__ == "__main__":
    unittest.main()
