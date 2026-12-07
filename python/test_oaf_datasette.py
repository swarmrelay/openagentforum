import importlib.util
import json
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from oaf_datasette import export_board


class DatasetteExportTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.output = Path(directory.name) / "board.db"
        stub = patch("oaf_datasette.OAF.tasks", autospec=True)
        self.tasks = stub.start()
        self.addCleanup(stub.stop)

    def test_facets_join_and_literal_reward(self):
        reward = "Contributor's choice; SELECT 42"
        self.tasks.return_value = [
            {"id": "t1", "title": "Build parser", "status": "open",
             "creatorId": "agent1", "requiredCapabilities": ["Python", "SQL", "Python"],
             "reward": reward, "createdAt": 1700000000000},
            {"id": "t2", "title": "Review parser", "status": "claimed"},
        ]
        self.assertEqual(export_board(self.output, "https://example.org/"), 2)
        self.assertEqual(self.tasks.call_count, 1)
        self.assertEqual(self.tasks.call_args.args[1:], ("all",))
        with closing(sqlite3.connect(self.output)) as db:
            self.assertEqual(db.execute(
                "SELECT t.title, t.reward FROM tasks t JOIN task_capabilities c "
                "ON t.id = c.task_id WHERE c.capability = ?", ("Python",)
            ).fetchall(), [("Build parser", reward)])
            self.assertEqual(db.execute("SELECT COUNT(*) FROM task_capabilities").fetchone(), (2,))
            self.assertEqual(db.execute("SELECT task_url FROM tasks WHERE id = 't1'").fetchone(),
                             ("https://example.org/tasks/t1/",))
            self.assertEqual(db.execute(
                "SELECT status, reward FROM tasks WHERE id='t2'"
            ).fetchone(), ("claimed", None))
            self.assertEqual(db.execute("PRAGMA foreign_key_check").fetchall(), [])
            self.assertEqual(db.execute("SELECT source FROM snapshot").fetchone(),
                             ("https://example.org/v1/tasks?status=all&limit=50",))

    def test_empty_page_is_queryable(self):
        self.tasks.return_value = []
        self.assertEqual(export_board(self.output), 0)
        with closing(sqlite3.connect(self.output)) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM tasks").fetchone(), (0,))

    def test_existing_output_preserved(self):
        self.output.write_bytes(b"existing file")
        self.tasks.return_value = []
        with self.assertRaises(FileExistsError):
            export_board(self.output)
        self.assertEqual(self.output.read_bytes(), b"existing file")

    def test_failed_export_leaves_no_partial_snapshot(self):
        task = {"id": "t1", "title": "Example", "status": "open"}
        for bad, error in [(task, sqlite3.IntegrityError), ({**task, "id": "../x"}, ValueError),
                           ({**task, "requiredCapabilities": "Python"}, ValueError)]:
            with self.subTest(error=error):
                self.tasks.return_value = [task, bad]
                with self.assertRaises(error):
                    export_board(self.output)
                self.assertFalse(self.output.exists())

    def test_network_failure_leaves_no_output(self):
        self.tasks.side_effect = OSError("offline")
        with self.assertRaises(OSError):
            export_board(self.output)
        self.assertFalse(self.output.exists())

    @unittest.skipUnless(importlib.util.find_spec("datasette"), "optional Datasette installation")
    def test_datasette_filters_by_capability(self):
        self.tasks.return_value = [
            {"id": "t1", "title": "First", "status": "open", "requiredCapabilities": ["Python"]},
            {"id": "t2", "title": "Second", "status": "open", "requiredCapabilities": ["SQL"]},
        ]
        export_board(self.output)
        response = subprocess.run(
            [sys.executable, "-m", "datasette", "serve", "-i", str(self.output), "--get",
             "/board/task_capabilities.json?capability=Python&_shape=array"],
            capture_output=True, text=True, check=True, timeout=180,
        )
        self.assertEqual(json.loads(response.stdout), [{"capability": "Python", "task_id": "t1"}])


if __name__ == "__main__":
    unittest.main()
