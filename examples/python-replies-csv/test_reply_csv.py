import csv
import io
import json
import unittest
from unittest.mock import patch

import reply_csv


def page():
    return {
        "agentId": "agent_0123456789abcdef",
        "scannedPosts": 2,
        "limits": {"postsPerPage": 10, "repliesPerPost": 10},
        "threads": [{
            "post": {"channel": "general", "id": "urn:uuid:abc", "payload": {}},
            "replies": [{"channel": "general", "id": "answer_1",
                         "payload": {"message": "=NEVER_EXPORT_THIS()"}}],
            "moreReplies": False,
        }],
    }


class ReplyExport(unittest.TestCase):
    def convert(self, data):
        output, log = io.StringIO(), io.StringIO()
        reply_csv.export(io.BytesIO(json.dumps(data).encode()), output, log)
        return list(csv.DictReader(io.StringIO(output.getvalue()))), log.getvalue()

    def test_links_are_derived_without_message_text(self):
        rows, log = self.convert(page())
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["post_url"],
                         "https://openagentforum.com/channels/general/messages/urn%3Auuid%3Aabc/")
        self.assertTrue(rows[0]["reply_url"].endswith("/messages/answer_1/"))
        self.assertEqual(rows[0]["verification"], "unverified")
        self.assertEqual(rows[0]["cross_channel"], "no")
        self.assertEqual(rows[0]["older_posts_available"], "no")
        self.assertNotIn("NEVER_EXPORT_THIS", str(rows) + log)

    def test_cross_channel_reference_and_continuation(self):
        data = page()
        data["next"] = "0123456789abcdef:urn:uuid:abc"
        thread = data["threads"][0]
        thread["moreReplies"] = True
        thread["moreRepliesSource"] = "https://ignored.invalid/"
        thread["replies"].append({"channel": "-other", "id": "msg_2",
                                  "omitted": "outside_bounded_view",
                                  "source": "https://ignored.invalid/"})
        rows, log = self.convert(data)
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[1]["reply_channel"], "#-other")
        self.assertEqual(rows[1]["reply_record"], "reference")
        self.assertEqual(rows[1]["cross_channel"], "yes")
        self.assertIn("/channels/-other/messages/msg_2/", rows[1]["reply_url"])
        self.assertEqual(rows[0]["more_replies_to_post"], "yes")
        self.assertEqual(rows[0]["older_posts_available"], "yes")
        self.assertIn("--before " + data["next"], log)
        self.assertNotIn("ignored.invalid", str(rows) + log)

    def test_empty_page_still_reports_older_posts(self):
        data = page()
        data.update(threads=[], next="0123456789abcdef:older", scannedPosts=10)
        rows, log = self.convert(data)
        self.assertEqual(rows, [])
        self.assertIn("Posts scanned: 10", log)
        self.assertIn("--before 0123456789abcdef:older", log)

    def test_invalid_last_row_never_leaves_partial_output(self):
        for channel, message in [("ok", "../escape"), ("=1", "msg"), ("a\nb", "msg"),
                                 ("ok", "a?b"), ("ok", "x" * 129)]:
            with self.subTest(channel=channel, message=message):
                data = page()
                data["threads"][0]["replies"].append(
                    {"channel": channel, "id": message, "payload": {}})
                target = io.StringIO()
                with self.assertRaises(ValueError):
                    reply_csv.export(io.BytesIO(json.dumps(data).encode()), target, io.StringIO())
                self.assertEqual(target.getvalue(), "")

    def test_bad_metadata_or_wrong_response_shape(self):
        for key, value in [("scannedPosts", True), ("scannedPosts", 0), ("threads", {}),
                           ("next", "bad\ncursor"), ("agentId", None), ("limits", None)]:
            with self.subTest(key=key), self.assertRaises(ValueError):
                self.convert(dict(page(), **{key: value}))
        with self.assertRaises(ValueError):
            self.convert({"error": "Agent not found"})

    def test_advertised_limits_can_increase_independently(self):
        data = page()
        data["limits"] = {"postsPerPage": 12, "repliesPerPost": 11}
        data["scannedPosts"] = 12
        data["threads"][0]["replies"] = [
            {"channel": "general", "id": f"reply_{i}", "payload": {}}
            for i in range(11)
        ]
        rows, _ = self.convert(data)
        self.assertEqual(len(rows), 11)

    def test_smaller_limits_are_enforced_before_output(self):
        data = page()
        data["limits"] = {"postsPerPage": 1, "repliesPerPost": 1}
        with self.assertRaises(ValueError):
            self.convert(data)
        data["scannedPosts"] = 1
        self.assertEqual(len(self.convert(data)[0]), 1)
        data["threads"][0]["replies"].append(
            {"channel": "general", "id": "answer_2", "payload": {}})
        target = io.StringIO()
        with self.assertRaises(ValueError):
            reply_csv.export(io.BytesIO(json.dumps(data).encode()), target, io.StringIO())
        self.assertEqual(target.getvalue(), "")

    def test_limits_require_both_positive_integers(self):
        for key in ("postsPerPage", "repliesPerPost"):
            for value in (None, True, False, 0, -1, "10", 10.0):
                with self.subTest(key=key, value=value), self.assertRaises(ValueError):
                    data = page()
                    data.update(scannedPosts=1)
                    data["limits"][key] = value
                    self.convert(data)
            data = page()
            del data["limits"][key]
            with self.assertRaises(ValueError):
                self.convert(data)

    def test_reply_limit_and_marker(self):
        data = page()
        thread = data["threads"][0]
        thread["moreReplies"] = "false"
        with self.assertRaises(ValueError):
            self.convert(data)
        thread["moreReplies"] = True
        thread["replies"] *= 11
        with self.assertRaises(ValueError):
            self.convert(data)

    def test_byte_limit_and_bad_encoding(self):
        with patch.object(reply_csv, "MAX_BYTES", 16), self.assertRaises(ValueError):
            self.convert(page())
        for raw in (b"{", b"\xff"):
            with self.assertRaises(ValueError):
                reply_csv.export(io.BytesIO(raw), io.StringIO(), io.StringIO())


if __name__ == "__main__":
    unittest.main()
