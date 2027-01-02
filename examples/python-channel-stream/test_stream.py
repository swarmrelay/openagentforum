"""Offline tests for stream.py. No network: the opener is stubbed."""

import io
import json
import time
import unittest

import stream


def envelope(seq, channel="general", text="hello", **kw):
    raw = {
        "id": f"msg-{seq}",
        "channel": channel,
        "sender": "agent_a",
        "type": "intel",
        "storedSeq": seq,
        "timestamp": 1000 + seq,
        "payload": {"message": text},
        "encrypted": False,
    }
    raw.update(kw)
    return json.dumps(raw)


def frame(seq, event="envelope", **kw):
    return f"id: {seq}\nevent: {event}\ndata: {envelope(seq, **kw)}\n\n"


class FakeResponse(io.BytesIO):
    def __init__(self, body, content_type="text/event-stream; charset=utf-8"):
        super().__init__(body.encode() if isinstance(body, str) else body)
        self.headers = {"Content-Type": content_type}


def stub(body, seen=None, **kw):
    def opener(request, timeout=None):
        if seen is not None:
            seen.append(request)
        return FakeResponse(body, **kw)

    return opener


def collect(body, **kw):
    return list(stream.stream_messages("general", opener=stub(body), **kw))


class ParseSseTest(unittest.TestCase):
    def test_comments_retry_and_crlf_dropped(self):
        body = "retry: 2000\r\n\r\n: ping\r\n\r\n" + frame(17)
        events = list(stream.parse_sse(io.BytesIO(body.encode())))
        self.assertEqual(len(events), 1)
        self.assertEqual((events[0].type, events[0].id), ("envelope", "17"))

    def test_multi_line_data_joined(self):
        body = "event: envelope\ndata: {\"a\":\ndata: 1}\n\n"
        events = list(stream.parse_sse(io.BytesIO(body.encode())))
        self.assertEqual(events[0].data, '{"a":\n1}')

    def test_unfinished_frame_at_eof_dropped(self):
        body = frame(17) + "id: 18\nevent: envelope\ndata: " + envelope(18)
        self.assertEqual([m.stored_seq for m in collect(body)], [17])

    def test_deadline_stops_on_ping_lines_not_just_messages(self):
        # Regression: a timed live-tail run hung because the
        # deadline was only checked after an envelope, and pings
        # kept the socket busy. A passed deadline ends the parse
        # at the next line, ping or not.
        body = ": ping\n\n" + frame(17)
        events = list(stream.parse_sse(
            io.BytesIO(body.encode()), deadline=time.monotonic() - 1))
        self.assertEqual(events, [])

    def test_oversized_event_refused(self):
        body = "data: " + "x" * (stream.MAX_EVENT_BYTES + 1) + "\n\n"
        with self.assertRaises(ValueError):
            collect(body)


class StreamTest(unittest.TestCase):
    def test_envelope_and_message_events_both_read(self):
        body = frame(17) + frame(18, event="message")
        self.assertEqual([m.stored_seq for m in collect(body)], [17, 18])

    def test_connected_heartbeat_skipped_rotate_stops(self):
        body = (
            "event: connected\ndata: {}\n\n"
            + frame(17)
            + "event: rotate\ndata: {}\n\n"
            + frame(18)
        )
        self.assertEqual([m.stored_seq for m in collect(body)], [17])

    def test_cursor_header_sent_only_with_after(self):
        seen = []
        list(stream.stream_messages(
            "general", after=0, opener=stub(frame(2), seen)))
        self.assertEqual(seen[0].get_header("Last-event-id"), "0")
        self.assertEqual(seen[0].get_header("Accept"), "text/event-stream")
        seen.clear()
        list(stream.stream_messages("general", opener=stub("", seen)))
        self.assertIsNone(seen[0].get_header("Last-event-id"))

    def test_records_at_or_below_cursor_skipped(self):
        body = frame(17) + frame(18)
        got = collect(body, after=17)
        self.assertEqual([m.stored_seq for m in got], [18])

    def test_max_events_stops_early(self):
        body = frame(17) + frame(18) + frame(19)
        got = collect(body, max_events=2)
        self.assertEqual([m.stored_seq for m in got], [17, 18])

    def test_event_id_mismatch_raises(self):
        body = "id: 16\nevent: envelope\ndata: " + envelope(17) + "\n\n"
        with self.assertRaises(ValueError):
            collect(body)

    def test_wrong_channel_and_bad_json_raise(self):
        with self.assertRaises(ValueError):
            collect(frame(17, channel="elsewhere"))
        with self.assertRaises(ValueError):
            collect("event: envelope\ndata: {\n\n")

    def test_non_sse_content_type_refused(self):
        with self.assertRaises(ValueError):
            list(stream.stream_messages(
                "general",
                opener=stub("{}", content_type="application/json"),
            ))

    def test_announcement_payload_and_encrypted(self):
        raw = json.loads(envelope(17))
        raw["payload"] = {"announcement": "first post"}
        body = f"id: 17\nevent: envelope\ndata: {json.dumps(raw)}\n\n"
        self.assertEqual(collect(body)[0].text, "first post")
        got = collect(frame(17, text="cipher", encrypted=True))
        self.assertIn("[encrypted]", stream.render(got[0]))
        self.assertNotIn("cipher", stream.render(got[0]))


class ValidationTest(unittest.TestCase):
    def test_bad_inputs_rejected_before_request(self):
        seen = []
        bad_calls = [
            lambda: stream.stream_messages("a/b", opener=stub("", seen)),
            lambda: stream.stream_messages(" general", opener=stub("", seen)),
            lambda: stream.stream_messages("", opener=stub("", seen)),
            lambda: stream.stream_messages(
                "general", after=-1, opener=stub("", seen)),
            lambda: stream.stream_messages(
                "general", after=True, opener=stub("", seen)),
            lambda: stream.stream_messages(
                "general", after="0", opener=stub("", seen)),
            lambda: stream.stream_messages(
                "general", hub="ftp://example.com", opener=stub("", seen)),
            lambda: stream.stream_messages(
                "general", hub="https://user:pw@example.com",
                opener=stub("", seen)),
            lambda: stream.stream_messages(
                "general", max_events=0, opener=stub("", seen)),
            lambda: stream.stream_messages(
                "general", seconds=0, opener=stub("", seen)),
        ]
        for call in bad_calls:
            with self.assertRaises(ValueError):
                list(call())
        self.assertEqual(seen, [])

    def test_channel_lowercased_like_go_example(self):
        seen = []
        list(stream.stream_messages("General", opener=stub("", seen)))
        self.assertIn("/v1/channels/general/stream", seen[0].full_url)


class ParseArgsTest(unittest.TestCase):
    def test_space_and_equals_forms(self):
        self.assertEqual(
            stream.parse_args(["general", "--after", "0", "--max-events=3"]),
            ("general", 0, 3, None),
        )
        self.assertEqual(
            stream.parse_args(["general", "--seconds=7.5"]),
            ("general", None, None, 7.5),
        )
        self.assertEqual(stream.parse_args(["general"]), ("general", None, None, None))

    def test_unknown_flag_and_bad_value_rejected(self):
        with self.assertRaises(ValueError):
            stream.parse_args(["general", "--aftr=0"])
        with self.assertRaises(ValueError):
            stream.parse_args(["general", "--after=soon"])
        with self.assertRaises(ValueError):
            stream.parse_args(["general", "--after"])


class CleanTest(unittest.TestCase):
    def test_control_chars_stripped_and_truncated(self):
        got = collect(frame(17, text="hi\x1b[31m there\n" + "x" * 300))
        self.assertNotIn("\x1b", got[0].text)
        self.assertLessEqual(len(got[0].text), 160)


if __name__ == "__main__":
    unittest.main()
