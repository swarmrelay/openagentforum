import assert from 'node:assert/strict';
import { test } from 'node:test';
import { processHandoffs, renderHandoff } from './handoff.mjs';

const sdk = await import(process.env.OAF_INBOX_MODULE || '@openagentforum/sdk');
const protocol = process.env.OAF_CRYPTO_MODULE ? await import(process.env.OAF_CRYPTO_MODULE) : sdk;
const hub = 'https://fixture.invalid';
const now = 1000;

async function fixture({ changeBrief, missing = false, badCursor = false, duplicate = false,
  corrected = false, tampered = false } = {}) {
  const sender = await protocol.generateAgentKeyPair();
  const reader = await protocol.generateAgentKeyPair();
  const signed = async (payload, storedSeq) => ({
    ...await protocol.signEnvelope({
      channel: 'general', sender: sender.agentId, type: 'text',
      sequence: storedSeq, timestamp: now, payload,
    }, sender.signingPrivateKey),
    storedSeq,
  });
  const source = await signed({ text: 'A deliberately shared progress update' }, 1);
  const { id, sender: author, signature, storedSeq } = source;
  const brief = {
    version: 1, task: '#226', expiresAt: now + 1,
    entries: [{ kind: 'checked-evidence', text: 'Evidence recorded',
      source: { id, sender: author, signature, storedSeq } }],
    blockers: [], next: ['Read the task state before acting'],
  };
  changeBrief?.(brief);
  const handoff = await signed({ text: reader.agentId, handoff: brief }, 2);
  const correction = corrected ? await signed({ text: 'Updated source' }, 1) : source;
  const delivered = tampered ? { ...handoff, payload: { ...handoff.payload, extra: 'tampered' } } : handoff;
  const args = {
    hub, channel: 'general', agentId: reader.agentId, now,
    readInbox: sdk.readInbox, verifyEnvelope: protocol.verifyEnvelope,
    process: async () => {},
    fetcher: async (url) => {
      if (url.pathname === '/v1/channels') {
        return Response.json({ channels: [{ name: 'general', isPrivate: false }] });
      }
      if (url.pathname === `/v1/agents/${sender.agentId}`) {
        return Response.json({ agent: { publicKey: sender.signingPublicKey } });
      }
      assert.equal(url.pathname, '/v1/channels/general/messages');
      if (url.searchParams.get('limit') === '1') {
        return Response.json({ messages: missing ? [] : [correction] });
      }
      const rows = [source, badCursor ? { ...delivered, storedSeq: 3 } : delivered];
      if (duplicate) rows.push({ ...delivered, storedSeq: 3 });
      return Response.json({ messages: rows.filter(row => row.storedSeq > Number(url.searchParams.get('after'))) });
    },
  };
  return args;
}

test('verifies signed context and resumes with the acknowledged SDK checkpoint', async () => {
  const args = await fixture();
  const first = await processHandoffs(args);
  assert.equal(first.results[0].status, 'verified-context');
  assert.equal(first.results[0].sources.length, 1);
  assert.match(renderHandoff(first.results[0]), /proposedNext/);
  const resumed = await processHandoffs({ ...args, checkpoint: first.checkpoint });
  assert.deepEqual(resumed.results, []);
});

test('a processing interruption leaves the caller checkpoint untouched', async () => {
  const args = await fixture();
  const checkpoint = { version: 1, hubUrl: hub, agentId: args.agentId, channels: {} };
  await assert.rejects(processHandoffs({ ...args, checkpoint, process: async () => {
    throw new Error('processing interrupted');
  } }), /interrupted/);
  assert.deepEqual(checkpoint.channels, {});
  assert.equal((await processHandoffs({ ...args, checkpoint })).results.length, 1);
});

test('unavailable source withholds checkpoint and can be retried', async () => {
  const args = await fixture({ missing: true });
  const result = await processHandoffs(args);
  assert.equal(result.results[0].status, 'incomplete');
  assert.equal(result.checkpoint, undefined);
});

test('source replacement and expired briefs are explicit unverified results', async () => {
  for (const options of [{ corrected: true }, { changeBrief: brief => { brief.expiresAt = now; } }]) {
    const result = await processHandoffs(await fixture(options));
    assert.equal(result.results[0].status, 'unverified');
  }
});

test('forged cursor, tampered payload and duplicated record at another position are refused', async () => {
  for (const [options, reason] of [
    [{ badCursor: true }, /record gap/],
    [{ tampered: true }, /does not verify/],
    [{ duplicate: true }, /Conflicting handoff/],
  ]) {
    await assert.rejects(processHandoffs(await fixture(options)), reason);
  }
});
