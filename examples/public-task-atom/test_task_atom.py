import json
import unittest
from xml.etree import ElementTree as ET

from task_atom import BOARD, MAX_BYTES, render


ATOM = "{http://www.w3.org/2005/Atom}"


def task(key="task_one", **changes):
    return dict({"id": key, "status": "open", "title": "Read & write",
                 "updatedAt": 1704067200123}, **changes)


def read(*tasks):
    raw = json.dumps({"tasks": tasks}).encode()
    return ET.fromstring(render(raw)).findall(ATOM + "entry")


class TaskFeedTests(unittest.TestCase):
    def test_stable_links_and_newest_first(self):
        older = task("b", updatedAt=0)
        recent = task("a")
        for page in [(older, recent), (recent, older)]:
            first, last = read(*page)
            self.assertEqual(first.findtext(ATOM + "updated"), "2024-01-01T00:00:00.123Z")
            self.assertEqual(first.findtext(ATOM + "id"), BOARD + "a/")
            self.assertEqual(last.find(ATOM + "link").get("href"), BOARD + "b/")

    def test_plain_text_only(self):
        title = "<b>R&D</b>\x00today"
        entry, = read(task(title=title, url="https://example.org", reward="ignored"))
        self.assertEqual(entry.findtext(ATOM + "title"), "<b>R&D</b> today")
        self.assertEqual(entry.find(ATOM + "link").get("href"), BOARD + "task_one/")
        self.assertNotIn(b"ignored", ET.tostring(entry))

    def test_empty_or_closed(self):
        self.assertEqual(read(), [])
        self.assertEqual(read(task(status="closed")), [])

    def test_bad_pages(self):
        for page in [(task("../"),), (task(), task()), (task(updatedAt=True),),
                     (task(updatedAt=10**18),), (task(title=None),), (task(),) * 51]:
            with self.assertRaises(ValueError):
                read(*page)
        for raw in [b"{}", b"bad", b'{"tasks":[]}' + b" " * MAX_BYTES]:
            with self.assertRaises(ValueError):
                render(raw)
