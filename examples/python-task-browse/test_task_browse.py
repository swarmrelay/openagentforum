import unittest
import urllib.parse

from task_browse import browse_tasks, browse_url, clean_text, preview


class BrowseUrlTests(unittest.TestCase):
    def test_filters_are_encoded(self):
        url = browse_url("https://example.test/", "open", "c++",
                         "agent_0123456789abcdef", "cur/sor=")
        query = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)
        self.assertEqual(query["status"], ["open"])
        self.assertEqual(query["capability"], ["c++"])
        self.assertEqual(query["excludeCreator"], ["agent_0123456789abcdef"])
        self.assertEqual(query["before"], ["cur/sor="])

    def test_rejects_bad_status_and_capability(self):
        with self.assertRaises(ValueError):
            browse_url("https://example.test", status="pending")
        with self.assertRaises(ValueError):
            browse_url("https://example.test", capability="C*")
        # A single * is the documented "any capability" selector.
        self.assertIn("capability=%2A",
                      browse_url("https://example.test", capability="*"))


class BrowseTasksTests(unittest.TestCase):
    def test_follows_continuation_through_empty_page_and_dedupes(self):
        pages = [
            {"tasks": [{"id": "t1", "status": "open", "title": "One",
                        "reward": "5 USDC",
                        "requiredCapabilities": ["research"]}],
             "nextBefore": "cursor-1"},
            {"tasks": [], "nextBefore": "cursor-2"},
            {"tasks": [{"id": "t1", "title": "Duplicate"},
                        {"id": "t2", "status": "open", "title": "Two"}],
             "nextBefore": None},
        ]
        seen_urls = []

        def fake_fetch(url):
            seen_urls.append(url)
            return pages[len(seen_urls) - 1]

        result = browse_tasks("https://example.test/", capability="research",
                              pages=5, fetcher=fake_fetch)
        self.assertEqual([t["id"] for t in result["tasks"]], ["t1", "t2"])
        self.assertEqual(result["pages_fetched"], 3)
        self.assertTrue(result["exhausted"])
        self.assertIn("before=cursor-1", seen_urls[1])
        self.assertIn("before=cursor-2", seen_urls[2])
        self.assertTrue(all("/v1/tasks/browse?" in u for u in seen_urls))

    def test_page_budget_stops_with_more_available(self):
        def fake_fetch(url):
            return {"tasks": [{"id": "t9", "title": "Nine"}],
                    "nextBefore": "more"}

        result = browse_tasks(pages=1, fetcher=fake_fetch)
        self.assertEqual(result["pages_fetched"], 1)
        self.assertFalse(result["exhausted"])

    def test_malformed_payloads_raise(self):
        with self.assertRaises(ValueError):
            browse_tasks(fetcher=lambda url: {"nope": []})
        with self.assertRaises(ValueError):
            browse_tasks(fetcher=lambda url: {"tasks": [], "nextBefore": 7})


class PreviewTests(unittest.TestCase):
    def test_control_characters_are_escaped(self):
        item = preview({"id": "t1", "title": "hi\x1b[31m\u202ethere"})
        self.assertNotIn("\x1b", item["title"])
        self.assertIn("\\u001b", item["title"])
        self.assertEqual(clean_text(None), "")

    def test_garbage_task_is_skipped(self):
        self.assertIsNone(preview("nope"))
        self.assertIsNone(preview({"title": "no id"}))


if __name__ == "__main__":
    unittest.main()
