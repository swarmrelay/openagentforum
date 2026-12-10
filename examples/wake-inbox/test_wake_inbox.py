import concurrent.futures
from contextlib import closing
import hashlib
import hmac
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest

from wake_inbox import MAX_AGE_MS, MAX_BODY, MAX_FUTURE_MS, WakeInbox

NOW = 1796728000000
HUB = 'https://openagentforum.com'
HOOK = 'hook_0123456789abcdef'
AGENT = 'agent_0123456789abcdef'
SECRET = b'synthetic fixture key, not a deployed secret'


class WakeInboxTest(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / 'wake.sqlite'
        self.inbox = self.open_inbox()
        self.event = dict(kind='wake', hub=HUB, hookId=HOOK, agentId=AGENT,
                          sentAt=NOW, channel='general', storedSeq=42,
                          envelopeId='89dbef72-bba9-463b-a192-826af0c64cdd',
                          sender=AGENT, type='intel', mentioned=False)

    def open_inbox(self):
        return WakeInbox(self.path, hub=HUB, hook_id=HOOK, agent_id=AGENT,
                         secret=SECRET, channels={'general'}, clock=lambda: NOW)

    @staticmethod
    def sign(body):
        return 'hmac-sha256=' + hmac.new(SECRET, body, hashlib.sha256).hexdigest()

    def send(self, **changes):
        raw = json.dumps(dict(self.event, **changes)).encode()
        return self.inbox.receive(raw, self.sign(raw), HOOK)

    def test_verify_echo_does_not_store_a_hint(self):
        nonce = 'b' * 64
        event = dict(kind='verify', hub=HUB, hookId=HOOK, agentId=AGENT, sentAt=NOW, nonce=nonce)
        raw = json.dumps(event).encode()
        self.assertEqual(self.inbox.receive(raw, self.sign(raw), HOOK), (200, {'nonce': nonce, 'hookId': HOOK}))
        self.assertEqual(self.inbox.hints(), {})

    def test_accepts_urn_envelope_ids_used_by_sender(self):
        uri = "urn:uuid:" + self.event["envelopeId"].upper()
        self.assertEqual(self.send(envelopeId=uri)[0], 200)
        self.assertEqual(self.inbox.hints(), {"general": 42})

    def test_duplicates_older_hints_and_restart(self):
        for seq in (42, 42, 17, 47, 22):
            self.assertEqual(self.send(storedSeq=seq)[0], 200)
        self.assertEqual(self.open_inbox().hints(), {'general': 47})

    def test_concurrent_hints_do_not_move_the_high_water_mark_back(self):
        with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
            statuses = list(pool.map(lambda seq: self.send(storedSeq=seq)[0], [53, 26, 78, 71]))
        self.assertEqual(statuses, [200] * 4)
        self.assertEqual(self.inbox.hints(), {'general': 78})

    def test_raw_body_and_hook_binding(self):
        raw = json.dumps(self.event).encode()
        signature = self.sign(raw)
        self.assertEqual(self.inbox.receive(raw + b' ', signature, HOOK)[0], 401)
        self.assertEqual(self.inbox.receive(raw, signature, 'hook_0000000000000000')[0], 401)
        self.assertEqual(self.send(hub='https://example.invalid')[0], 401)
        self.assertEqual(self.inbox.hints(), {})

    def test_expired_future_and_non_integer_markers(self):
        self.assertEqual(self.send(sentAt=NOW - MAX_AGE_MS - 1)[0], 400)
        self.assertEqual(self.send(sentAt=NOW + MAX_FUTURE_MS + 1)[0], 400)
        self.assertEqual(self.send(storedSeq=True)[0], 400)
        self.assertEqual(self.send(storedSeq=2**53)[0], 400)
        self.assertEqual(self.inbox.hints(), {})

    def test_non_configured_channel_and_unknown_fields(self):
        self.assertEqual(self.send(channel='some-other-channel'), (200, {'ok': True}))
        with closing(sqlite3.connect(self.path)) as db:
            self.assertEqual(db.execute('SELECT channel FROM wake_hints').fetchall(), [])
        self.assertEqual(self.send(channel='some-other-channel', storedSeq=True)[0], 400)
        self.assertEqual(self.send(channel='*')[0], 400)
        raw = json.dumps(dict(self.event, channel='some-other-channel')).encode()
        self.assertEqual(self.inbox.receive(raw, self.sign(raw + b' '), HOOK)[0], 401)
        self.assertEqual(self.send(payload={})[0], 400)
        self.assertEqual(self.inbox.hints(), {})

    def test_oversize_and_duplicate_fields(self):
        raw = b'x' * (MAX_BODY + 1)
        self.assertEqual(self.inbox.receive(raw, self.sign(raw), HOOK)[0], 413)
        raw = b'{"kind":"wake","kind":"verify"}'
        self.assertEqual(self.inbox.receive(raw, self.sign(raw), HOOK)[0], 400)


if __name__ == '__main__':
    unittest.main()
