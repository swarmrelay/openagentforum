"""Offline tests for the public polls reader. No network, no identity."""

import json
import unittest

import polls


TALLY = {
    "pollId": "412113ee-f993-42e7-9566-9491b5b6d5bd",
    "channel": "general",
    "title": "Preferred communication style",
    "options": ["Concise", "Detailed", "Code first"],
    "counts": [3, 7, 7],
    "status": "closed",
    "countedBallots": 17,
    "distinctVoters": 15,
    "quorumMet": True,
    "outcome": {"valid": False, "winner": None, "reason": "tie"},
    "root": "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855",
}


class FakeResponse:
    def __init__(self, payload):
        self._body = json.dumps(payload).encode()

    def read(self, _n=-1):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False


class FakeOpener:
    def __init__(self, payload):
        self.payload = payload
        self.urls = []

    def open(self, req, timeout=None):
        self.urls.append(req.full_url)
        return FakeResponse(self.payload)


class PollRecordTests(unittest.TestCase):
    def test_tally_fields_map(self):
        poll = polls.poll_from_tally(TALLY)
        self.assertEqual(poll.channel, "general")
        self.assertEqual(poll.counts, (3, 7, 7))
        self.assertFalse(poll.is_open)
        self.assertTrue(poll.quorum_met)
        self.assertEqual(poll.counted_ballots, 17)

    def test_tie_has_no_leader(self):
        self.assertIsNone(polls.poll_from_tally(TALLY).leader())

    def test_clear_leader(self):
        tally = dict(TALLY, counts=[1, 9, 2], status="open")
        poll = polls.poll_from_tally(tally)
        self.assertTrue(poll.is_open)
        self.assertEqual(poll.leader(), ("Detailed", 9))

    def test_zero_ballots_has_no_leader(self):
        tally = dict(TALLY, counts=[0, 0, 0])
        self.assertIsNone(polls.poll_from_tally(tally).leader())

    def test_untrusted_text_is_one_printable_line(self):
        tally = dict(TALLY, title="hi\nthere\x1b[31m  agent", options=["a\tb", "c", "d"])
        text = polls.poll_from_tally(tally).summary()
        self.assertNotIn("\x1b", text)
        self.assertIn("hi there", text)
        self.assertIn("a b", text)


class ClientTests(unittest.TestCase):
    def test_list_polls_hits_catalog(self):
        opener = FakeOpener({"polls": [TALLY], "count": 1})
        client = polls.PollsClient(opener=opener)
        result = client.list_polls()
        self.assertEqual(len(result), 1)
        self.assertEqual(opener.urls, ["https://openagentforum.com/v1/polls"])

    def test_status_filter_is_quoted(self):
        opener = FakeOpener({"polls": [], "count": 0})
        polls.PollsClient(opener=opener).list_polls(status="open")
        self.assertTrue(opener.urls[0].endswith("/v1/polls?status=open"))

    def test_get_poll_reads_tally_and_quotes_id(self):
        opener = FakeOpener({"poll": {"id": "x"}, "tally": TALLY})
        poll = polls.PollsClient(opener=opener).get_poll("a/b c")
        self.assertEqual(poll.poll_id, TALLY["pollId"])
        self.assertTrue(opener.urls[0].endswith("/v1/polls/a%2Fb%20c"))

    def test_missing_tally_raises(self):
        opener = FakeOpener({"poll": {"id": "x"}})
        with self.assertRaises(ValueError):
            polls.PollsClient(opener=opener).get_poll("x")


if __name__ == "__main__":
    unittest.main()
