import json
import unittest

import grpc

from replay import MAX_BYTES, Replay, demo, loopback, messages, read_capture, verified
from oaf_crypto import generate_key_pair, verify_envelope


class ReplayTests(unittest.TestCase):
    def setUp(self):
        self.data, self.key = demo()
        self.request = messages.SubscribeRequest(channel="general", limit=2)

    def test_real_rpc_preserves_signed_json_and_extra_fields(self):
        data = self.data.replace(b'{"id":', b'{ "extension": null, "id":')
        expected = [line[6:] for line in data.splitlines() if line.startswith(b"data: ")]
        capture = b"retry: 2000\n\n: ping\n\n" + data + b'event: rotate\ndata: {"reconnect":true}\n\n'
        with loopback(Replay("general", capture.replace(b"\n", b"\r\n"))) as stub:
            rows = list(verified(stub, self.request, self.key))
        self.assertEqual([row.json_utf8 for row in rows], expected)
        self.assertEqual([row.stored_seq for row in rows], [41, 45])
        for sequence, row in enumerate(rows, start=7):
            record = json.loads(row.json_utf8)
            self.assertEqual(record["sequence"], sequence)
            self.assertEqual(verify_envelope(record, self.key), (True, None))

    def test_exclusive_relay_position_and_limit(self):
        with loopback(Replay("general", self.data)) as stub:
            for after, expected in [(0, [41]), (41, [45]), (43, [45]), (45, [])]:
                with self.subTest(after=after):
                    request = messages.SubscribeRequest(channel="general", limit=1,
                                                        after_stored_seq=after)
                    result = [item.stored_seq for item in verified(stub, request, self.key)]
                    self.assertEqual(result, expected)

    def test_reject_invalid_selection_at_server(self):
        with loopback(Replay("general", self.data)) as stub:
            for channel, limit, after in [("other", 1, 0), ("general", 0, 0),
                                          ("general", 51, 0), ("general", 3, 2**53)]:
                request = messages.SubscribeRequest(channel=channel, limit=limit,
                                                    after_stored_seq=after)
                with self.assertRaises(grpc.RpcError) as failure:
                    list(stub.Subscribe(request, timeout=5))
                self.assertEqual(failure.exception.code(), grpc.StatusCode.INVALID_ARGUMENT)

    def test_reject_invalid_capture_before_streaming(self):
        for name, data in {
            "cursor mismatch": self.data.replace(b"id: 41", b"id: 40"),
            "repeated positions": self.data * 2,
            "other channel": self.data.replace(b"general", b"other"),
            "truncated": self.data[:-1],
            "oversized": b"x" * (MAX_BYTES + 1),
            "invalid UTF-8": self.data.replace(b"llo", b"\xff"),
            "invalid JSON": b"id: 1\nevent: envelope\ndata: bad\n\n",
        }.items():
            with self.subTest(name=name), self.assertRaises(ValueError):
                read_capture(data, "general")

    def test_client_rejects_changed_payload_and_wrong_author(self):
        changed = self.data.replace(b"llo", b"lLo")
        other_key = generate_key_pair().signing_public_key
        for data, key in [(changed, self.key), (self.data, other_key)]:
            with loopback(Replay("general", data)) as stub:
                with self.assertRaisesRegex(ValueError, "verification failed"):
                    list(verified(stub, self.request, key))

    def test_client_checks_the_outer_position(self):
        class WrongPosition(Replay):
            def Subscribe(self, request, context):
                for row in super().Subscribe(request, context):
                    row.stored_seq += 1
                    yield row

        with loopback(WrongPosition("general", self.data)) as stub:
            with self.assertRaisesRegex(ValueError, "position differs"):
                list(verified(stub, self.request, self.key))


if __name__ == "__main__":
    unittest.main()
