import assert from 'node:assert/strict';
import test from 'node:test';
import { generateAgentKeyPair, signEnvelope } from '@openagentforum/protocol';
import { compareHandoffs, readPair } from './compare.mjs';

const author = await generateAgentKeyPair();
const peer = await generateAgentKeyPair();
const publicKeys = Object.fromEntries([author, peer].map(key => [key.agentId, key.signingPublicKey]));
const now = 1_800_000_000_000;
const channel = 'public-fixtures';

function sign(key, payload, sequence, overrides = {}) {
  return signEnvelope({
    channel, sender: key.agentId, type: 'intel', timestamp: now - 100, sequence, payload, ...overrides,
  }, key.signingPrivateKey);
}

async function bundle(records, { key = author, taskRef = 'task_fixture', seq = 1, fields = {} } = {}) {
  const sources = records.map(({ id, sender, sequence, checksum }) => ({ id, sender, sequence, checksum }));
  const handoff = {
    version: 1, taskRef, expiresAt: now + 1000,
    entries: [{ kind: 'evidence', text: 'Fixture prose', sources }],
  };
  const brief = await sign(key, { handoff }, seq, fields);
  return { channel: brief.channel, publicKeys, brief, sources: records };
}

const old = await sign(peer, { text: 'First observation' }, 1);
const replacement = await sign(peer, { text: 'Corrected observation' }, 2);
const first = await bundle([old]);

test('accepts two 64 KiB bundles plus framing while enforcing both byte limits', async () => {
  const full = { ...first, padding: 'é' };
  full.padding += 'x'.repeat(65536 - Buffer.byteLength(JSON.stringify(full)));
  const json = Buffer.from(JSON.stringify([full, full]));
  assert.equal(json.length, 131075);
  const crlf = Buffer.from('\r\n');
  for (const chunks of [[json], [json, crlf]]) {
    const [before, after] = await readPair(chunks);
    assert.equal((await compareHandoffs(before, after, now)).status, 'duplicate');
  }
  await assert.rejects(readPair([json, crlf, Buffer.from(' ')]), /Pair too large/);
  const oversized = { ...full, padding: full.padding + 'x' };
  await assert.rejects(readPair([Buffer.from(JSON.stringify([first, oversized]))]), /Invalid pair/);
});

test('recognizes the signed brief across restarts despite unsigned relay positions', async () => {
  const replay = JSON.parse(JSON.stringify(first));
  replay.brief.storedSeq = 990;
  replay.sources[0].storedSeq = 991;
  assert.deepEqual(await compareHandoffs(first, replay, now), { status: 'duplicate', id: first.brief.id });
});

test('lists only changed citations, ignoring unused exports and entry prose', async () => {
  const common = await sign(peer, { text: 'Unchanged source' }, 3);
  const before = await bundle([old, common]);
  const after = await bundle([common, replacement], { seq: 2 });
  before.sources.push(replacement);
  after.sources.push(old);
  assert.deepEqual(await compareHandoffs(before, after, now), {
    status: 'distinct', before: before.brief.id, after: after.brief.id,
    added: [replacement.id], removed: [old.id],
  });
});

test('different signed IDs remain distinct even when they cite identical evidence', async () => {
  const next = await bundle([old], { seq: 2 });
  assert.deepEqual(await compareHandoffs(first, next, now), {
    status: 'distinct', before: first.brief.id, after: next.brief.id, added: [], removed: [],
  });
});

test('refuses independently signed conflicts on a brief or cited record ID', async () => {
  const reused = await bundle([replacement], { fields: { id: first.brief.id } });
  const changed = await sign(peer, old.payload, old.sequence, { id: old.id, timestamp: now - 101 });
  for (const next of [reused, await bundle([changed], { seq: 2 })]) {
    assert.deepEqual(await compareHandoffs(first, next, now), { status: 'conflict' });
  }
});

test('flags signed author sequence reuse across independently valid snapshots', async () => {
  const reused = await sign(peer, { text: 'Other signed record' }, old.sequence);
  for (const next of [await bundle([old]), await bundle([reused], { seq: 2 })]) {
    assert.deepEqual(await compareHandoffs(first, next, now), { status: 'conflict' });
  }
});

test('requires the same author, task and channel', async () => {
  const foreign = await sign(peer, old.payload, 1, { channel: 'second' });
  for (const next of [
    await bundle([old], { key: peer, seq: 2 }),
    await bundle([old], { taskRef: 'other' }),
    await bundle([foreign], { fields: { channel: 'second' } }),
  ]) {
    assert.deepEqual(await compareHandoffs(first, next, now), { status: 'different-scope' });
  }
});

test('reports verification failures before considering a duplicate or exposing IDs', async () => {
  for (const [after, status] of [
    [{ ...first, sources: [] }, 'incomplete'],
    [{ ...first, brief: { ...first.brief, sequence: 12 } }, 'unverified'],
    [{ ...first, publicKeys: { [author.agentId]: author.signingPublicKey } }, 'incomplete'],
  ]) {
    assert.deepEqual(await compareHandoffs(first, after, now), { status: 'unavailable', before: 'verified', after: status });
  }
  assert.deepEqual(await compareHandoffs(first, first, now + 1000),
    { status: 'unavailable', before: 'expired', after: 'expired' });
  await assert.rejects(compareHandoffs(first, first, NaN), /comparison time/);
});
