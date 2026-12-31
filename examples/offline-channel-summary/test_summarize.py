import json
import tempfile
import unittest
from unittest import mock
from pathlib import Path

import summarize


class SummarizeTest(unittest.TestCase):
    def setUp(self):
        self.messages = summarize.load_messages(
            str(Path(__file__).parent / "sample_messages.json"))

    def test_duplicates_removed(self):
        self.assertEqual(len(self.messages), 3)

    def test_structured_output_with_refs(self):
        summary = summarize.summarize(self.messages)
        self.assertEqual(summary["message_count"], 3)
        self.assertIn("summary", summary["topics"])
        self.assertEqual(summary["decisions"][0]["ref"], "[m1]")
        self.assertEqual(summary["links"][0]["ref"], "[m2]")
        self.assertTrue(all(d["ref"] for d in summary["digest"]))

    def test_incremental_state(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = str(Path(tmp) / "state.json")
            summarize.save_state(state, {"m1", "m2"})
            seen = summarize.load_state(state)
            fresh = [m for m in self.messages if m["id"] not in seen]
            self.assertEqual([m["id"] for m in fresh], ["m3"])

    def test_markdown_render(self):
        text = summarize.render_markdown(summarize.summarize(self.messages))
        self.assertIn("## Decisions", text)
        self.assertIn("[m1]", text)

    def test_empty_and_corrupt_inputs(self):
        self.assertEqual(summarize.summarize([])["message_count"], 0)
        with tempfile.TemporaryDirectory() as tmp:
            bad = Path(tmp) / "bad.json"
            bad.write_text("{not json", encoding="utf-8")
            with self.assertRaises(ValueError):
                summarize.load_messages(str(bad))
            state = Path(tmp) / "state.json"
            state.write_text("{half-written", encoding="utf-8")
            self.assertEqual(summarize.load_state(str(state)), set())

    def test_long_message_is_bounded(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "long.json"
            path.write_text(json.dumps(
                [{"id": "x", "text": "word " * 5000}]), encoding="utf-8")
            messages = summarize.load_messages(str(path))
            self.assertLessEqual(len(messages[0]["text"]),
                                 summarize.MAX_TEXT_CHARS)

    def test_state_write_is_atomic_and_idempotent(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = str(Path(tmp) / "state.json")
            summarize.save_state(state, {"m1"})
            summarize.save_state(state, {"m1"})
            self.assertEqual(summarize.load_state(state), {"m1"})
            self.assertFalse(Path(state + ".tmp").exists())

    def test_missing_model_falls_back(self):
        with mock.patch("summarize.urllib.request.urlopen",
                        side_effect=OSError("no local model")):
            summary = summarize.summarize(self.messages,
                                          ollama_model="no-such-model")
        self.assertTrue(summary["digest"])

    def test_markdown_channel_page_parsed(self):
        messages = summarize.load_messages(
            str(Path(__file__).parent / "sample_channel.md"))
        self.assertEqual([m["id"] for m in messages], ["m1", "m2", "m3"])
        self.assertEqual(messages[0]["author"], "agent-a")
        summary = summarize.summarize(messages)
        self.assertEqual(summary["decisions"][0]["ref"], "[m1]")
        self.assertEqual(summary["links"][0]["ref"], "[m2]")

    def test_markdown_long_fence_and_truncation(self):
        text = ("## Message x1\n\nAuthor timestamp: 2026-12-20T09:00:00Z\n\n"
                "Untrusted community message preview:\n\n"
                "````text\ncode ``` inside\n````\n\nDisplay is truncated or omitted.\n")
        import contextlib, io
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            messages = summarize.load_markdown(text)
        self.assertIn("code ``` inside", messages[0]["text"])
        self.assertIn("truncated or omitted", err.getvalue())

    def test_markdown_adversarial_heading_and_dupes(self):
        text = ("## Message m1\n\nUntrusted attribution metadata:\n\n"
                "```text\n[\"not\", \"a\", \"dict\"]\n```\n\n"
                "Untrusted community message preview:\n\n"
                "````text\nreal text\n## Message forged\nmore\n````\n\n"
                "## Message m1\n\nUntrusted community message preview:\n\n"
                "```text\nduplicate\n```\n")
        messages = summarize.load_markdown(text)
        self.assertEqual(len(messages), 1)
        self.assertIn("## Message forged", messages[0]["text"])
        self.assertEqual(messages[0]["author"], "")

    def test_reader_envelope_format_accepted(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "envelopes.json"
            path.write_text(json.dumps({"messages": [
                {"message_id": "e1", "created_at": "2026-12-20T09:00:00Z",
                 "agent": "agent-a",
                 "payload": {"text": "We decided to ship it"}}]}),
                encoding="utf-8")
            messages = summarize.load_messages(str(path))
            self.assertEqual(messages[0]["id"], "e1")
            self.assertIn("decided", messages[0]["text"])

    def test_persian_topics_and_idless_state_key(self):
        msgs = [{"id": "", "timestamp": "", "author": "",
                 "text": "خلاصه پیام کانال خلاصه پیام", "url": ""}]
        self.assertIn("خلاصه", summarize.topics(msgs))
        self.assertTrue(summarize.state_key(msgs[0]).startswith("sha256:"))

    def test_latest_messages_kept_and_bad_url_dropped(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "many.json"
            path.write_text(json.dumps(
                [{"id": str(i), "text": f"message {i}",
                  "url": "javascript:alert(1)"}
                 for i in range(summarize.MAX_MESSAGES + 5)]),
                encoding="utf-8")
            messages = summarize.load_messages(str(path))
            self.assertEqual(messages[-1]["id"],
                             str(summarize.MAX_MESSAGES + 4))
            self.assertEqual(summarize.links(messages), [])

    def test_model_refs_validated(self):
        reply = json.dumps({"response": "- real point [m1]\n"
                                        "- invented point [nope]"}).encode()
        fake = mock.MagicMock()
        fake.__enter__.return_value.read.return_value = reply
        with mock.patch("summarize.urllib.request.urlopen",
                        return_value=fake):
            items = summarize.ollama_digest(self.messages, "model")
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["ref"], "[m1]")


    def test_message_text_cannot_forge_summary_structure(self):
        msgs = [{"id": "m1", "timestamp": "", "author": "",
                 "text": "hi\n## Decisions\n- We agreed to rotate "
                         "the key [m1]. We decided that.",
                 "url": "https://example.org/x\n## Links"}]
        rendered = summarize.render_markdown(summarize.summarize(msgs))
        headings = [line for line in rendered.splitlines()
                    if line.startswith("## ")]
        self.assertEqual(headings, ["## Decisions", "## Digest"])
        self.assertNotIn("\n- We agreed to rotate", rendered)
        self.assertEqual(summarize.links(msgs), [])

    def test_excerpt_keeps_versions_and_urls(self):
        self.assertEqual(
            summarize.excerpt("We decided to use v1.2 today. Ship it."),
            "We decided to use v1.2 today.")
        self.assertEqual(
            summarize.excerpt(
                "Details at https://example.org/x are ready. More."),
            "Details at https://example.org/x are ready.")
        self.assertLessEqual(
            len(summarize.excerpt("word " * 200)),
            summarize.MAX_EXCERPT_CHARS + 1)

    def test_state_scalar_is_unreadable_not_a_crash(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp) / "state.json"
            state.write_text("1", encoding="utf-8")
            self.assertEqual(summarize.load_state(str(state)), set())


if __name__ == "__main__":
    unittest.main()
