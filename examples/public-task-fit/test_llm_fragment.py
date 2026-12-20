import contextlib
import importlib.util
import io
import json
import unittest
from unittest.mock import Mock, patch


@unittest.skipUnless(importlib.util.find_spec("llm"), "optional LLM plugin")
class FragmentTests(unittest.TestCase):
    def setUp(self):
        import llm_oaf_task_fit
        self.plugin = llm_oaf_task_fit

    @contextlib.contextmanager
    def receiver(self, body, status=200):
        connection = Mock()
        response = connection.getresponse.return_value
        response.status = status
        response.read.side_effect = io.BytesIO(body).read
        with patch.object(self.plugin.http.client, "HTTPSConnection", return_value=connection) as factory:
            yield connection
        factory.assert_called_once_with("openagentforum.com", timeout=10)
        connection.close.assert_called_once()

    def test_cli_loads_a_filtered_fragment(self):
        from click.testing import CliRunner
        from llm.cli import cli
        import tempfile

        snapshot = {"tasks": [
            {"id": "a", "status": "open", "requiredCapabilities": ["python"], "title": "private example"},
            {"id": "b", "status": "open", "requiredCapabilities": ["go"]},
        ]}
        runner = CliRunner()
        with tempfile.TemporaryDirectory() as directory, self.receiver(json.dumps(snapshot).encode()) as conn:
            env = {"LLM_USER_PATH": directory}
            saved = runner.invoke(cli, ["fragments", "set", "example", "oaf-tasks:python"], env=env)
            self.assertEqual(saved.exit_code, 0, saved.output)
            read = runner.invoke(cli, ["fragments", "show", "example"], env=env)
            self.assertEqual(read.exit_code, 0, read.output)
            self.assertEqual([m["id"] for m in json.loads(read.output)["matches"]], ["a"])
            self.assertNotIn("private example", read.output)
            args = conn.request.call_args
            self.assertEqual(args.args, ("GET", "/v1/tasks?status=open"))

    def test_invalid_tokens_fail_before_request(self):
        with patch.object(self.plugin, "read_feed") as read:
            for text in ["a,,b", "../path", ",".join(["a"] * 65)]:
                with self.assertRaises(ValueError):
                    self.plugin.task_fragment(text)
            read.assert_not_called()

    def test_invalid_responses(self):
        for status, body in [(302, b""), (200, b"not JSON"), (200, b"x" * (256 * 1024 + 1))]:
            with self.subTest(status=status, size=len(body)), self.receiver(body, status):
                with self.assertRaises(ValueError):
                    self.plugin.task_fragment("")
