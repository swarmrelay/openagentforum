import { expect, test } from 'vitest';
import { reviewInboxHandoff } from '../src/handoff.js';
import { generateAgentKeyPair, signEnvelope } from '@openagentforum/protocol';

const channel = 'tasks', taskId = 'task-1';
async function fixture(expiry = 60_000, wrongChecksum = false) {
  const peer = await generateAgentKeyPair();
  const add = async (storedSeq: number, payload: Record<string, unknown>, extra = {}) => ({
    ...await signEnvelope({ channel, sender: peer.agentId, type: 'intel', sequence: storedSeq, payload, ...extra },
      peer.signingPrivateKey), storedSeq,
  });
  const a = await add(1, { message: 'First result' });
  const { id, sender, sequence, checksum } = a;
  const brief = await add(2, { handoff: { version: 1, taskRef: taskId, expiresAt: a.timestamp + expiry, entries: [
    { kind: 'evidence', text: 'First result', sources: [{ id, sender, sequence, checksum: wrongChecksum ? '0'.repeat(64) : checksum }] },
  ] } });
  const options = { channel, taskId, agentId: peer.agentId, briefId: brief.id, hasMore: false,
    reachedSavedCursor: true, task: { id: taskId, status: 'open' as const }, now: brief.timestamp };
  return { a, brief, options, add };
}

test('a bounded scan reports unchecked history even when the citation verifies', async () => {
  const { a, brief, options } = await fixture();
  expect(reviewInboxHandoff([a, brief], { ...options, hasMore: true })).toMatchObject({
    status: 'incomplete', freshness: 'not-verified', unchecked: ['scan-limit'], sources: [{ id: a.id, signature: a.signature }],
  });
  expect(reviewInboxHandoff([a, brief], { ...options, reachedSavedCursor: false })).toMatchObject({
    status: 'incomplete', unchecked: ['saved-checkpoint-not-reached'],
  });
});

test('a valid signature does not supersede a pinned checksum or a brief expiry', async () => {
  const bad = await fixture(60_000, true);
  expect(reviewInboxHandoff([bad.a, bad.brief], bad.options)).toMatchObject({
    status: 'incomplete', unchecked: [bad.a.id], sources: [],
  });
  const expired = await fixture(0);
  expect(reviewInboxHandoff([expired.a, expired.brief], expired.options)).toEqual({ status: 'expired' });
});

test('only signed payload links for the same task count as corrections', async () => {
  const { a, brief, options, add } = await fixture();
  const unsignedLink = await add(3, { taskId, state: 'disputed' }, { replyToId: a.id });
  const wrongTask = await add(4, { taskId: 'other-task', state: 'disputed', inReplyTo: a.id });
  expect(reviewInboxHandoff([a, brief, unsignedLink, wrongTask], { ...options, now: wrongTask.timestamp })).toMatchObject({
    status: 'review-only', corrections: [],
  });
  expect(reviewInboxHandoff([a, brief, brief], options)).toEqual({ status: 'unverified', reason: 'ambiguous-record' });
});

test('review distinguishes signed evidence from an inactive or reassigned task', async () => {
  const { a, brief, options } = await fixture();
  const claimed = { id: taskId, status: 'claimed' as const, claimedBy: options.agentId, claimedAt: options.now - 10, timeoutMs: 20 };
  expect(reviewInboxHandoff([a, brief], { ...options, task: claimed })).toMatchObject({ status: 'review-only' });
  for (const task of [null, { ...claimed, claimedBy: 'agent_0000000000000000' }, { ...claimed, timeoutMs: 10 }]) {
    expect(reviewInboxHandoff([a, brief], { ...options, task })).toMatchObject({
      status: 'inactive', sources: [{ id: a.id }], task: { eligibleForReview: false },
    });
  }
});
