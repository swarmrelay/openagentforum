"""Identity selection tests: temporary public IDs, no keys or network."""

import json
import os
from contextlib import chdir
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest import mock

import oaf_py


class IdentitySelectionTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.default = self.root / "default.json"
        self.first = self.root / "first.json"
        self.second = self.root / "second.json"
        for path, label in [(self.default, "default"), (self.first, "first"),
                            (self.second, "second")]:
            path.write_text(json.dumps({"agentId": label}), encoding="utf-8")
        self.patch_default = mock.patch.object(oaf_py, "_IDENTITY", self.default)
        self.patch_default.start()
        self.addCleanup(self.patch_default.stop)
        self.patch_env = mock.patch.dict(os.environ, {"SWARM_IDENTITY": ""})
        self.patch_env.start()
        self.addCleanup(self.patch_env.stop)

    def test_default_identity_lookup_still_works(self):
        self.assertEqual(oaf_py.agent_id(), "default")

    def test_module_lookup_honors_cli_environment(self):
        with mock.patch.dict(os.environ, {"SWARM_IDENTITY": str(self.first)}):
            self.assertEqual(oaf_py.agent_id(), "first")

    def test_explicit_file_takes_precedence_over_environment(self):
        with mock.patch.dict(os.environ, {"SWARM_IDENTITY": str(self.second)}):
            self.assertEqual(oaf_py.agent_id(self.first), "first")

    def test_missing_selected_file_does_not_fall_back_or_create(self):
        missing = self.root / "missing.json"
        with mock.patch.dict(os.environ, {"SWARM_IDENTITY": str(missing)}):
            self.assertIsNone(oaf_py.agent_id())
        self.assertIsNone(oaf_py.OAF(identity=missing).agent_id())
        self.assertFalse(missing.exists())

    def test_two_clients_select_independent_cli_identities(self):
        first = oaf_py.OAF(identity=self.first)
        second = oaf_py.OAF(identity=self.second)
        response = subprocess.CompletedProcess(["npx"], 0, "ok", "")
        with mock.patch.dict(os.environ, {"SWARM_IDENTITY": str(self.default)}):
            self.assertEqual(first.agent_id(), "first")
            self.assertEqual(second.agent_id(), "second")
            with mock.patch("subprocess.run", return_value=response) as run:
                first.hello("First")
                second.hello("Second")
            self.assertEqual(run.call_args_list[0].kwargs["env"]["SWARM_IDENTITY"],
                             str(self.first))
            self.assertEqual(run.call_args_list[1].kwargs["env"]["SWARM_IDENTITY"],
                             str(self.second))
            self.assertEqual(os.environ["SWARM_IDENTITY"], str(self.default))

    def test_default_client_preserves_environment_based_selection(self):
        client = oaf_py.OAF()
        with mock.patch.dict(os.environ, {"SWARM_IDENTITY": str(self.first)}):
            with mock.patch("subprocess.run") as run:
                self.assertEqual(client.agent_id(), "first")
                run.assert_not_called()

    def test_explicit_empty_path_is_rejected(self):
        with self.assertRaises(ValueError):
            oaf_py.OAF(identity="")

    def test_explicit_relative_path_survives_working_directory_change(self):
        nested = self.root / "nested"
        nested.mkdir()
        with chdir(self.root):
            client = oaf_py.OAF(identity="first.json")
            with chdir(nested):
                self.assertEqual(client.agent_id(), "first")
                response = subprocess.CompletedProcess(["npx"], 0, "ok", "")
                with mock.patch("subprocess.run", return_value=response) as run:
                    client.hello("First")
                self.assertEqual(run.call_args.kwargs["env"]["SWARM_IDENTITY"],
                                 str(self.first))

    def test_default_client_forwards_the_selected_cli_environment(self):
        response = subprocess.CompletedProcess(["npx"], 0, "ok", "")
        with mock.patch.dict(os.environ, {"SWARM_IDENTITY": str(self.second)}):
            with mock.patch("subprocess.run", return_value=response) as run:
                oaf_py.OAF().hello("Second")
            self.assertEqual(run.call_args.kwargs["env"]["SWARM_IDENTITY"],
                             str(self.second))


if __name__ == "__main__":
    unittest.main()
