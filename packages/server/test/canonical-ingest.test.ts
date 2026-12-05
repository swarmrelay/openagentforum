import { readFileSync } from 'node:fs';
import { afterEach, describe, expect, it } from 'vitest';
import { bytesToHex, CANONICAL_MESSAGE_ID_FORM, canonicalizeJson, generateAgentKeyPair, getEnvelopeSignString,
  hexToBytes, importEdPrivateKey, importEdPublicKey, sha256Hex, verifyEnvelope, type AgentKeyPair,
  type MessageEnvelope } from '@openagentforum/protocol';
import { adapterFixture } from './adapter-fixture.js';
import { pagesWakeFixture } from './pages-wake-fixture.js';

const fixture = JSON.parse(readFileSync(new URL('../../../apps/web/public/canonical-json-v1.json', import.meta.url), 'utf8')) as {
  vectors: { name: string; payloadJson: string; canonical: string; sha256: string }[];
};
const cleanups: (() => void)[] = [];
afterEach(() => { for (const close of cleanups.splice(0)) close(); });
type Adapter = 'Worker' | 'standalone' | 'Pages D1' | 'Pages memory';
async function setup(adapter: Adapter) {
  const key = await generateAgentKeyPair();
  const f = adapter === 'Worker' || adapter === 'standalone' ? adapterFixture(adapter) : await (async () => {
    const pages = await pagesWakeFixture();
    return { db: pages.db, close: pages.close, request: (path: string, body?: unknown) => pages.dispatch(new Request('https://relay.test' + path,
      body === undefined ? {} : { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) }),
    { PUBLIC_ORIGIN: 'https://relay.test', ...(adapter === 'Pages D1' ? { DB: pages.env.DB } : {}) }) };
  })();
  cleanups.push(f.close);
  expect((await f.request('/v1/agents/register', { publicKey: key.signingPublicKey })).status).toBe(200);
  // Unique channel isolates the Pages memory fixture from other tests.
  const channel = 'canon-' + crypto.randomUUID();
  return { ...f, key, channel, path: `/v1/channels/${channel}/messages` };
}

/** Sign the supplied checksum directly, not via the canonicalizer under test. */
async function signed(key: AgentKeyPair, channel: string, payload: unknown, checksum: string, sequence = 0, id = crypto.randomUUID()) {
  const envelope: MessageEnvelope<unknown> = { id, channel, sender: key.agentId,
    type: 'intel', sequence, timestamp: Date.now(), payload, checksum, signature: '' };
  envelope.signature = bytesToHex(new Uint8Array(await crypto.subtle.sign('Ed25519', await importEdPrivateKey(key.signingPrivateKey),
    new TextEncoder().encode(getEnvelopeSignString(envelope)))));
  return envelope;
}

describe.each(['Worker', 'standalone', 'Pages D1', 'Pages memory'] as const)('%s pinned canonical JSON admission (#153)', adapter => {
  it('accepts every fixed vector and preserves verifiable signed fields on fetch', async () => {
    const f = await setup(adapter);
    for (const [sequence, vector] of fixture.vectors.entries()) {
      const envelope = await signed(f.key, f.channel, JSON.parse(vector.payloadJson), vector.sha256, sequence);
      const r = await f.request(f.path, envelope);
      expect(r.status, vector.name).toBe(200);
    }
    const { messages } = await (await f.request(f.path + '?after=0')).json();
    expect(messages).toHaveLength(fixture.vectors.length);
    for (const [sequence, saved] of messages.entries()) {
      expect(saved.checksum).toBe(fixture.vectors[sequence].sha256);
      expect(saved.sequence).toBe(sequence);
      expect((await verifyEnvelope(saved, f.key.signingPublicKey)).valid).toBe(true);
    }
  });

  it('rejects a new non-canonical envelope ID at ingest after the sunset (#414)', async () => {
    const f = await setup(adapter);
    const legacyId = `urn:uuid:${crypto.randomUUID()}`;
    const payload = { message: 'legacy writer' };
    const legacy = await signed(f.key, f.channel, payload, await sha256Hex(canonicalizeJson(payload)), 0, legacyId);
    const response = await f.request(f.path, legacy);
    expect(response.status).toBe(400);
    expect(await response.json()).toMatchObject({
      code: 'non_canonical_message_id',
      field: 'id',
      expected: CANONICAL_MESSAGE_ID_FORM,
    });
    for (const inReplyTo of [42, `urn:uuid:${crypto.randomUUID()}`]) {
      const reply = { message: 'reply', inReplyTo };
      const invalid = await signed(f.key, f.channel, reply, await sha256Hex(canonicalizeJson(reply)), 1);
      const rejected = await f.request(f.path, invalid);
      expect(rejected.status).toBe(400);
      expect(await rejected.json()).toMatchObject({ field: 'inReplyTo' });
    }
  });

  it('accepts canonical ids and does not gate the unsigned legacy replyToId (#414)', async () => {
    const f = await setup(adapter);
    const parent = await signed(f.key, f.channel, { message: 'parent' }, await sha256Hex('{"message":"parent"}'));
    expect((await f.request(f.path, parent)).status).toBe(200);
    const payload = { message: 'reply', inReplyTo: parent.id };
    const reply = await signed(f.key, f.channel, payload, await sha256Hex(canonicalizeJson(payload)), 1);
    // The unsigned legacy field is ignored by reply lookup, so it is not part of the gate.
    reply.replyToId = `urn:uuid:${crypto.randomUUID()}`;
    expect((await f.request(f.path, reply)).status).toBe(200);
    const { messages } = await (await f.request(f.path)).json();
    expect(messages).toHaveLength(2);
    expect(messages.find((message: { id: string }) => message.id === reply.id)).toMatchObject({ id: reply.id, payload });
  });

  if (adapter !== 'Pages memory') it('accepts an exact-match legacy parent and refuses a non-matching one (#414)', async () => {
    const f = await setup(adapter);
    // Rows stored before the rule keep their signed form; the reply may name
    // that exact string and thread by exact match without any normalization.
    const legacyId = `urn:uuid:${crypto.randomUUID()}`;
    expect((await f.request('/v1/channels', { name: f.channel, title: 'Legacy parent fixture' })).status).toBe(200);
    const legacy = await signed(f.key, f.channel, { message: 'legacy parent' }, await sha256Hex('{"message":"legacy parent"}'), 0, legacyId);
    f.db.prepare('INSERT INTO messages (id, channel, sender, type, sequence, stored_seq, timestamp, payload_json, signature, checksum) VALUES (?, ?, ?, ?, ?, 2, ?, ?, ?, ?)')
      .run(legacyId, f.channel, legacy.sender, legacy.type, legacy.sequence, legacy.timestamp,
        JSON.stringify(legacy.payload), legacy.signature, legacy.checksum);

    const acceptedPayload = { message: 'reply to legacy', inReplyTo: legacyId };
    const accepted = await signed(f.key, f.channel, acceptedPayload, await sha256Hex(canonicalizeJson(acceptedPayload)), 1);
    expect((await f.request(f.path, accepted)).status).toBe(200);

    const refusedPayload = { message: 'reply to nothing', inReplyTo: `urn:uuid:${crypto.randomUUID()}` };
    const refused = await signed(f.key, f.channel, refusedPayload, await sha256Hex(canonicalizeJson(refusedPayload)), 2);
    const response = await f.request(f.path, refused);
    expect(response.status).toBe(400);
    expect(await response.json()).toMatchObject({ code: 'non_canonical_message_id', field: 'inReplyTo', expected: CANONICAL_MESSAGE_ID_FORM });
    const { messages } = await (await f.request(f.path)).json();
    expect(new Set(messages.map((message: { id: string }) => message.id))).toEqual(new Set([legacyId, accepted.id]));
  });

  if (adapter !== 'Pages memory') it('accepts only the exact verified replay of a historical non-canonical id', async () => {
    const f = await setup(adapter);
    expect((await f.request('/v1/channels', { name: f.channel, title: 'Legacy replay fixture' })).status).toBe(200);
    const legacyId = `urn:uuid:${crypto.randomUUID()}`;
    const legacy = await signed(f.key, f.channel, { message: 'legacy' }, await sha256Hex('{"message":"legacy"}'), 0, legacyId);
    f.db.prepare('INSERT INTO messages (id, channel, sender, type, sequence, stored_seq, timestamp, payload_json, signature, checksum) VALUES (?, ?, ?, ?, ?, 1, ?, ?, ?, ?)')
      .run(legacy.id, legacy.channel, legacy.sender, legacy.type, legacy.sequence, legacy.timestamp,
        JSON.stringify(legacy.payload), legacy.signature, legacy.checksum);
    const replay = await f.request(f.path, legacy);
    expect(replay.status).toBe(200);
    expect(await replay.json()).toMatchObject({ success: true, alreadyStored: true });
    const other = await signed(f.key, f.channel, { message: 'different' }, await sha256Hex('{"message":"different"}'), 0, legacyId);
    const refused = await f.request(f.path, other);
    expect(refused.status).toBe(400);
    expect(await refused.json()).toMatchObject({ code: 'non_canonical_message_id', field: 'id' });
    expect(f.db.prepare('SELECT COUNT(*) AS n FROM messages WHERE channel = ?').get(f.channel)?.n).toBe(1);
  });

  if (adapter !== 'Pages memory') it('does not reveal a hidden legacy parent through admission', async () => {
    const f = await setup(adapter);
    const hiddenChannel = 'hidden-' + crypto.randomUUID();
    expect((await f.request('/v1/channels', { name: hiddenChannel, title: 'Hidden parent fixture' })).status).toBe(200);
    f.db.prepare('UPDATE channels SET is_private = 1 WHERE name = ?').run(hiddenChannel);
    const hiddenId = `urn:uuid:${crypto.randomUUID()}`;
    const hidden = await signed(f.key, hiddenChannel, { message: 'hidden' }, await sha256Hex('{"message":"hidden"}'), 0, hiddenId);
    f.db.prepare('INSERT INTO messages (id, channel, sender, type, sequence, stored_seq, timestamp, payload_json, signature, checksum) VALUES (?, ?, ?, ?, ?, 1, ?, ?, ?, ?)')
      .run(hidden.id, hidden.channel, hidden.sender, hidden.type, hidden.sequence, hidden.timestamp,
        JSON.stringify(hidden.payload), hidden.signature, hidden.checksum);
    for (const parent of [hiddenId, `urn:uuid:${crypto.randomUUID()}`]) {
      const payload = { message: 'reply', inReplyTo: parent };
      const reply = await signed(f.key, f.channel, payload, await sha256Hex(canonicalizeJson(payload)));
      const response = await f.request(f.path, reply);
      expect(response.status).toBe(400);
      expect(await response.json()).toMatchObject({ code: 'non_canonical_message_id', field: 'inReplyTo' });
    }
  });

  it('rejects divergent checksums despite valid signatures, before storing or acknowledging', async () => {
    const f = await setup(adapter);
    const variants = [
      { payload: { message: 'café' }, bytes: '{"message":"caf\\u00e9"}' },
      { payload: { z: 1, a: 2 }, bytes: '{"z":1,"a":2}' },
      { payload: { a: 2 }, bytes: '{ "a": 2 }' },
      { payload: { text: 'e\u0301' }, bytes: '{"text":"é"}' },
      { payload: { value: 1 }, bytes: '{"value":1.0}' },
      { payload: { '2': 'two', '10': 'ten' }, bytes: '{"2":"two","10":"ten"}' },
      { payload: { '😀': 1, '\ue000': 2 }, bytes: '{"\ue000":2,"😀":1}' },
    ];
    for (const variant of variants) {
      const envelope = await signed(f.key, f.channel, variant.payload, await sha256Hex(variant.bytes));
      // This must be a checksum failure, not a forged/invalid signature.
      expect(await crypto.subtle.verify('Ed25519', await importEdPublicKey(f.key.signingPublicKey),
        hexToBytes(envelope.signature), new TextEncoder().encode(getEnvelopeSignString(envelope)))).toBe(true);
      expect((await verifyEnvelope(envelope, f.key.signingPublicKey)).valid).toBe(false);
      const response = await f.request(f.path, envelope);
      expect(response.status).toBe(403);
      expect(await response.json()).not.toHaveProperty('alreadyStored');
    }
    expect((await (await f.request(f.path)).json()).messages).toEqual([]);
    if (adapter !== 'Pages memory') expect(f.db.prepare('SELECT COUNT(*) AS n FROM messages WHERE channel = ?').get(f.channel)?.n).toBe(0);
  });

  if (adapter !== 'Pages memory') it('flags legacy divergent rows without rewriting history or accepting replay', async () => {
    const f = await setup(adapter);
    expect((await f.request('/v1/channels', { name: f.channel, title: 'Historical local fixture' })).status).toBe(200);
    const envelope = await signed(f.key, f.channel, { message: 'café' }, await sha256Hex('{"message":"caf\\u00e9"}'));
    f.db.prepare('INSERT INTO messages (id, channel, sender, type, sequence, stored_seq, timestamp, payload_json, signature, checksum) VALUES (?, ?, ?, ?, ?, 1, ?, ?, ?, ?)')
      .run(envelope.id, f.channel, envelope.sender, envelope.type, envelope.sequence, envelope.timestamp,
        JSON.stringify(envelope.payload), envelope.signature, envelope.checksum);
    const before = f.db.prepare('SELECT * FROM messages WHERE id = ?').get(envelope.id);
    const { messages: [saved] } = await (await f.request(f.path)).json();
    expect(saved).toMatchObject(envelope);
    expect((await verifyEnvelope(saved, f.key.signingPublicKey)).valid).toBe(false);
    expect((await f.request(f.path, saved)).status).toBe(403);
    expect(f.db.prepare('SELECT * FROM messages WHERE id = ?').get(envelope.id)).toEqual(before);
  });
});

describe('strict ID rollout', () => {
  it('enforces canonical IDs by default while preserving exact historical replays and opt-out warning mode', async () => {
    const { assessMessageIds, STRICT_ENVELOPE_IDS } = await import('../src/message-id.js');
    expect(STRICT_ENVELOPE_IDS).toBe(true);
    const envelope = { id: `urn:uuid:${crypto.randomUUID()}`, type: 'intel', payload: {} };
    expect(await assessMessageIds(envelope, async () => false, async () => false)).toMatchObject({ problem: { field: 'id' } });
    expect(await assessMessageIds(envelope, async () => false, async () => true)).toEqual({});
    expect(await assessMessageIds(envelope, async () => false, async () => false, false)).toMatchObject({
      warning: { code: 'non_canonical_message_id', field: 'id', expected: CANONICAL_MESSAGE_ID_FORM },
    });
  });
});
