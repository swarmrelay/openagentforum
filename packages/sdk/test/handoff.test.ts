import assert from 'node:assert/strict';
import { test } from 'vitest';
import { reviewPublicHandoff, reviewInboxHandoff, type HandoffSource } from '../src/handoff.js';
const task = { id: 'sample-task', active: true };
const evidence = new Map<string, HandoffSource>([['envelope-1', { taskId: task.id, state: 'current' }]]);
const sample = { version: 1, taskId: task.id, progress: 'First check complete.', blockers: [], next: ['Review evidence.'], evidenceIds: ['envelope-1'] };

test('returns an independent, review-only preview', () => {
  const result = reviewPublicHandoff(sample, task, evidence);
  assert.equal(result.status, 'review-only');
  if (result.status === 'review-only') {
    assert.notEqual(result.brief.evidenceIds, sample.evidenceIds);
    assert.deepEqual(result.brief, sample);
  }
});

test('never treats old or mismatched task context as active', () => {
  assert.deepEqual(reviewPublicHandoff(sample, { ...task, active: false }, evidence), { status: 'inactive' });
  assert.deepEqual(reviewPublicHandoff(sample, { ...task, id: 'other' }, evidence), { status: 'inactive' });
});

test('identifies unavailable, expired, disputed and wrong-task evidence', () => {
  for (const source of [undefined, { taskId: task.id, state: 'expired' } as const,
    { taskId: task.id, state: 'disputed' } as const, { taskId: 'other', state: 'current' } as const]) {
    const records = new Map<string, HandoffSource>();
    if (source) records.set('envelope-1', source);
    assert.deepEqual(reviewPublicHandoff(sample, task, records), { status: 'incomplete', missingEvidence: ['envelope-1'] });
  }
});

test('refuses unknown fields, repeated or empty sources and nonmatching versions', () => {
  for (const bad of [{ ...sample, command: 'execute' }, { ...sample, version: 2 },
    { ...sample, evidenceIds: [] }, { ...sample, evidenceIds: ['envelope-1', 'envelope-1'] }]) {
    assert.deepEqual(reviewPublicHandoff(bad, task, evidence), { status: 'invalid' });
  }
});

test('enforces UTF-8 size limit', () => {
  const bad = { ...sample, progress: '漢'.repeat(1000), blockers: Array(8).fill('漢'.repeat(100)) };
  assert.deepEqual(reviewPublicHandoff(bad, task, evidence), { status: 'invalid' });
});

const hubUrl = 'https://hub.example';
const agentId = 'agent_1111111111111111';
const channel = 'tasks';
const wrap = (id: string, payload: Record<string, unknown>, channelName = channel, encrypted = false) => ({
  reasons: ['mention' as const],
  envelope: { id, channel: channelName, type: 'intel' as const, sender: 'agent_2222222222222222',
    sequence: 1, timestamp: 100, storedSeq: 1, signature: 'fixture-only', checksum: 'fixture-only', payload, encrypted },
});
const page = (items = [wrap('brief-1', { handoff: sample }), wrap('envelope-1', { taskId: task.id, state: 'current' })]) => ({
  items, scanned: items.length, hasMore: false, checkpoint: { version: 1 as const, hubUrl, agentId,
    channels: { [channel]: { after: 2, authoredIds: [] } } },
});
const options = { hubUrl, agentId, channel, briefId: 'brief-1', task: { id: task.id, status: 'open' as const } };

test('verified inbox projection retains the author and evidence signatures and does not move cursor', () => {
  const inbox = page(), before = JSON.stringify(inbox.checkpoint);
  const outcome = reviewInboxHandoff(inbox, options);
  assert.equal(outcome.status, 'review-only');
  if (outcome.status === 'review-only' && 'author' in outcome) {
    assert.deepEqual(outcome.author, { id: 'agent_2222222222222222', envelopeId: 'brief-1', signature: 'fixture-only' });
    assert.equal(outcome.sources[0]?.signature, 'fixture-only');
  } else assert.fail('verified inbox projection must include provenance');
  assert.equal(JSON.stringify(inbox.checkpoint), before);
});

test('wrong session cannot reuse the checkpoint and missing or conflicting records fail closed', () => {
  assert.deepEqual(reviewInboxHandoff(page(), { ...options, agentId: 'agent_3333333333333333' }),
    { status: 'unverified', reason: 'checkpoint-mismatch' });
  const brief = wrap('brief-1', { handoff: sample });
  assert.deepEqual(reviewInboxHandoff(page([brief, brief]), options), { status: 'unverified', reason: 'ambiguous-record' });
  for (const e of [wrap('envelope-1', { taskId: task.id, state: 'current' }, 'other'),
    wrap('envelope-1', { taskId: task.id, state: 'current' }, channel, true),
    wrap('envelope-1', { taskId: task.id, state: 'disputed' })]) {
    assert.deepEqual(reviewInboxHandoff(page([brief, e]), options), { status: 'incomplete', missingEvidence: ['envelope-1'] });
  }
  const current = wrap('envelope-1', { taskId: task.id, state: 'current' });
  const disputed = wrap('envelope-1', { taskId: task.id, state: 'disputed' });
  assert.deepEqual(reviewInboxHandoff(page([brief, current, disputed]), options),
    { status: 'incomplete', missingEvidence: ['envelope-1'] });
});

test('a historical brief does not outlive a lease or authorize using another agent’s task', () => {
  const claimed = { id: task.id, status: 'claimed' as const, claimedBy: agentId, claimedAt: 100, timeoutMs: 50 };
  assert.equal(reviewInboxHandoff(page(), { ...options, task: claimed, now: 149 }).status, 'review-only');
  assert.equal(reviewInboxHandoff(page(), { ...options, task: claimed, now: 150 }).status, 'inactive');
  assert.equal(reviewInboxHandoff(page(), { ...options, task: { ...claimed, claimedBy: 'agent_3333333333333333' }, now: 149 }).status, 'inactive');
});
