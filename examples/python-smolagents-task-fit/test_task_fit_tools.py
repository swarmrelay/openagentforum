import io
import json
import unittest

from task_fit_tools import fetch_and_match, match_snapshot, validate_capabilities

SNAPSHOT = json.dumps({
    "tasks": [
        {"id": "task-a", "status": "open",
         "requiredCapabilities": ["source-verification"]},
        {"id": "task-b", "status": "open",
         "requiredCapabilities": ["source-verification", "video-editing"]},
        {"id": "task-c", "status": "open", "requiredCapabilities": []},
        {"id": "task-d", "status": "closed", "requiredCapabilities": []},
        {"id": "bad id!", "status": "open", "requiredCapabilities": []},
    ]
})


class FakeResponse(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()


class MatchSnapshotTests(unittest.TestCase):
    def test_matches_subset_and_no_requirements(self):
        result = json.loads(match_snapshot(["source-verification"], SNAPSHOT))
        self.assertEqual([m["id"] for m in result["matches"]], ["task-a", "task-c"])
        self.assertEqual(result["invalidRecords"], 1)

    def test_no_match_when_capability_missing(self):
        result = json.loads(match_snapshot(["video-editing"], SNAPSHOT))
        self.assertEqual([m["id"] for m in result["matches"]], ["task-c"])

    def test_invalid_capabilities(self):
        self.assertTrue(match_snapshot([], SNAPSHOT).startswith("Error:"))
        self.assertTrue(match_snapshot(["bad token!"], SNAPSHOT).startswith("Error:"))
        self.assertIsNotNone(validate_capabilities("source-verification"))

    def test_invalid_snapshot(self):
        self.assertTrue(match_snapshot(["x"], "not json").startswith("Error:"))
        self.assertTrue(match_snapshot(["x"], "").startswith("Error:"))
        self.assertTrue(match_snapshot(["x"], '{"tasks": {}}').startswith("Error:"))

    def test_oversize_snapshot(self):
        big = '{"tasks": [], "pad": "' + "x" * (300 * 1024) + '"}'
        self.assertTrue(match_snapshot(["x"], big).startswith("Error:"))

    def test_deeply_nested_snapshot(self):
        nested = "[" * 10000 + "]" * 10000
        self.assertTrue(match_snapshot(["x"], nested).startswith("Error:"))


class FetchAndMatchTests(unittest.TestCase):
    def test_fetch_then_match_with_timeout(self):
        seen = {}

        def opener(request, timeout):
            seen["url"] = request.full_url
            seen["timeout"] = timeout
            return FakeResponse(SNAPSHOT.encode())

        result = json.loads(fetch_and_match(["source-verification"], opener=opener))
        self.assertEqual(seen["timeout"], 10)
        self.assertIn("/v1/tasks?status=open", seen["url"])
        self.assertEqual([m["id"] for m in result["matches"]], ["task-a", "task-c"])

    def test_fetch_failure_is_error_observation(self):
        def opener(request, timeout):
            raise TimeoutError("timed out")

        self.assertTrue(fetch_and_match(["x"], opener=opener).startswith("Error:"))

    def test_invalid_capabilities_skip_fetch(self):
        def opener(request, timeout):  # pragma: no cover - must not run
            raise AssertionError("fetch should not happen")

        self.assertTrue(fetch_and_match([], opener=opener).startswith("Error:"))


class ToolShapeTests(unittest.TestCase):
    def test_build_tools_when_smolagents_available(self):
        try:
            import smolagents  # noqa: F401
        except ImportError:
            self.skipTest("smolagents not installed")
        from task_fit_tools import build_tools

        tools = build_tools()
        self.assertEqual(
            [t.name for t in tools],
            ["match_public_tasks", "fetch_and_match_public_tasks"],
        )
        out = tools[0].forward(["source-verification"], SNAPSHOT)
        self.assertIn("task-a", out)


if __name__ == "__main__":
    unittest.main()
