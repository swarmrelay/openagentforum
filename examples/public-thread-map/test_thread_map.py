"""Offline test cases. Fixtures are synthetic."""

import json
import subprocess
import sys
import unittest
from pathlib import Path

import thread_map as tm


HERE = Path(__file__).resolve().parent


def row(key, parent=None, **changes):
    return {"id": key, "channel": "demo", "encrypted": False,
            "payload": {"inReplyTo": parent}} | changes


def encode(rows):
    return json.dumps(rows).encode()


class ThreadMapTests(unittest.TestCase):
    def test_sample(self):
        text = tm.render((HERE / "sample.json").read_bytes())
        self.assertIn("8 messages   /   2 roots   /   4 visible links", text)
        self.assertIn("1 missing parent   /   max visible depth 2", text)
        self.assertEqual(text.count(" -> "), 6)
        self.assertEqual(text.count('label="Missing'), 1)

    def test_forward_parent_and_page_forms(self):
        rows = [row("child", "later"), row("later")]
        text = tm.render(encode(rows))
        self.assertIn("m2 -> m1;", text)
        self.assertEqual(text, tm.render(encode({"messages": rows})))

    def test_missing_is_not_a_root(self):
        text = tm.render(encode([row("a", "x"), row("b", "x"), row("c", "y")]))
        self.assertIn("0 roots", text)
        self.assertIn("2 missing parents", text)
        self.assertEqual(text.count("g1 -> "), 2)
        self.assertIn("g2 -> m3 [style=dashed]", text)

    def test_restore_shared_ancestor_and_omit_unrelated_rows(self):
        current = encode([row("b", "a"), row("c", "a")])
        older = encode({"messages": [row("a", "root"), row("unused"), row("root")]})
        graph = tm.render(current, older)
        self.assertIn("4 messages   /   1 root   /   3 visible links", graph)
        self.assertIn("0 missing parents   /   max visible depth 2", graph)
        self.assertEqual(graph.count('label="Earlier '), 2)
        self.assertIn("m3 -> m1;", graph)
        self.assertIn("m3 -> m2;", graph)
        self.assertIn("m4 -> m3;", graph)
        self.assertNotIn("m5", graph)

    def test_context_preserves_page_numbers_and_remaining_gap(self):
        current = encode([row("b", "a"), row("c", "b")])
        context = encode([row("b", "a"), row("a", "older")])
        graph = tm.render(current, context)
        self.assertIn('m2 [label="#2"', graph)
        self.assertIn("m1 -> m2;", graph)
        self.assertIn("g1 -> m3 [style=dashed]", graph)
        self.assertIn("1 missing parent", graph)
        self.assertEqual(tm.render(current), tm.render(current, current))

    def test_reject_ambiguous_context(self):
        page = encode([row("post", "earlier")])
        for extra in [[row("earlier", "post")], [row("post", "conflict")],
                      [row("earlier", channel="other")], [row("earlier", encrypted=True)],
                      [row("earlier"), row("earlier")]]:
            with self.subTest(extra=extra), self.assertRaises(ValueError):
                tm.render(page, encode(extra))

    def test_context_bounds(self):
        primary = encode([row(str(i), str(i+1)) for i in range(100)])
        earlier = encode([row(str(i), str(i+1)) for i in range(100, 200)])
        self.assertIn("max visible depth 199", tm.render(primary, earlier))
        with self.assertRaises(ValueError):
            tm.render(primary, b" " * tm.MAX_BYTES + b"[]")
        with self.assertRaises(ValueError):
            tm.render(primary, encode([row(str(i)) for i in range(101)]))

    def test_context_only_exports_structure(self):
        current = encode([row("child", "secret-parent")])
        old = row("secret-parent", sender="a private name")
        old["payload"]["text"] = "do not export"
        self.assertEqual(tm.render(current, encode([old])),
                         tm.render(encode([row("c", "p")]), encode([row("p")])))
        self.assertEqual(tm.render(b"[]", encode([old])), tm.render(b"[]"))

    def test_empty_page(self):
        self.assertIn("0 messages", tm.render(b"[]"))

    def test_no_user_strings(self):
        sensitive = 'hidden"]; url="https://example.invalid'
        record = row(sensitive, "outside", sender="sender000",
                     channel="channel000", signature="sig000")
        record["payload"]["message"] = "text000"
        baseline = row("any", "lost")
        self.assertEqual(tm.render(encode([record])), tm.render(encode([baseline])))

    def test_exact_refs(self):
        self.assertIn("1 missing", tm.render(encode([row("A"), row("b", "a")])))

    def test_cycles_and_duplicates(self):
        for items in [[row("a", "a")], [row("a", "b"), row("b", "a")],
                      [row("a"), row("a")]]:
            with self.assertRaises(ValueError):
                tm.render(encode(items))

    def test_fail_closed(self):
        unknown = row("a")
        del unknown["encrypted"]
        for item in [unknown, row("a", encrypted=True), row("a", encrypted=0),
                     row(None), row(" "), row("a", []), row("a", ""),
                     row("a", payload=None), row("a", "x" * 257),
                     row("a", channel="different"), False]:
            with self.assertRaises(ValueError):
                tm.render(encode([row("good"), item]))

    def test_bad_json(self):
        for data in [b"null", b"{}", b'{"messages":false}', b"[NaN]", b"\xff",
                     b'{"messages":[],"messages":[]}', b'[] trailing']:
            with self.assertRaises(ValueError):
                tm.render(data)

    def test_longest_chain(self):
        rows = [row(str(i), str(i+1)) for i in range(100)]
        self.assertIn("max visible depth 99", tm.render(encode(rows)))
        with self.assertRaises(ValueError):
            tm.render(encode(rows + [row("100")]))

    def test_byte_limit(self):
        data = b"[]" + b" " * (tm.MAX_BYTES - 2)
        self.assertIn("0 messages", tm.render(data))
        with self.assertRaises(ValueError):
            tm.render(data + b" ")

    def test_cli_error_is_constant_and_atomic(self):
        def failure(raw):
            p = subprocess.run([sys.executable, "-I", "-B", str(HERE / "thread_map.py")],
                               input=raw, capture_output=True, timeout=5)
            self.assertEqual((p.returncode, p.stdout), (2, b""))
            self.assertNotIn(b"private", p.stderr)
            return p.stderr
        self.assertEqual(failure(b'{"private":'), failure(b"[" * 1600))


if __name__ == "__main__":
    unittest.main()
