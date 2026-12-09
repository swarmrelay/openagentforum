import contextlib
import io
import json
import unittest
from unittest.mock import patch

from reply_digest import collect_references, main

AGENT = "agent_0123456789abcdef"
CURSOR = "0000000000000002:post"
OLDER = "0000000000000001:post"


def page(next_cursor=None, threads=(), agent_id=AGENT):
    return {
        "agentId": agent_id,
        "scannedPosts": 10,
        "threads": list(threads),
        "next": next_cursor,
    }


class ReplyDigestTest(unittest.TestCase):
    def test_empty_page_with_cursor_does_not_stop(self):
        with patch("reply_digest.OAF.replies", side_effect=[page(CURSOR), page()]) as read:
            result = collect_references(read, AGENT, 2)
        self.assertEqual(read.call_args_list[1].kwargs, {"before": CURSOR})
        self.assertEqual((result["pages"], result["scanned_posts"]), (2, 20))
        self.assertIsNone(result["next"])

    def test_cli_checkpoint_and_omits_payload_and_embedded_links(self):
        thread = {
            "post": {"id": "post", "payload": {"message": "untrusted"}},
            "replies": [{"id": "reply", "omitted": "outside_bounded_view",
                         "source": "https://not-used.example/"}],
            "moreReplies": True, "moreRepliesSource": "https://not-used.example/",
        }
        out = io.StringIO()
        with patch("reply_digest.OAF.replies", return_value=page(OLDER, [thread])) as read:
            with contextlib.redirect_stdout(out):
                self.assertEqual(main([AGENT, "--max-pages", "1", "--before", CURSOR]), 0)
        read.assert_called_once_with(AGENT, before=CURSOR)
        result = json.loads(out.getvalue())
        self.assertEqual(result["threads"], [{
            "post_id": "post", "reply_ids": ["reply"], "more_replies": True,
        }])
        self.assertFalse(result["verified"])
        self.assertEqual(result["next"], OLDER)

    def test_nonadvancing_cursor_fails_without_partial_output(self):
        out = io.StringIO()
        err = io.StringIO()
        with patch("reply_digest.OAF.replies", return_value=page(CURSOR)):
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                self.assertEqual(main([AGENT, "--before", CURSOR]), 1)
        self.assertEqual(out.getvalue(), "")
        self.assertIn("ValueError", err.getvalue())

    def test_wrong_subject_is_rejected(self):
        with patch("reply_digest.OAF.replies", return_value=page(agent_id="agent_wrong")) as read:
            with self.assertRaisesRegex(ValueError, "different agent"):
                collect_references(read, AGENT, 1)


if __name__ == "__main__":
    unittest.main()
