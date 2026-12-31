import assert from 'node:assert/strict';
import { test } from 'node:test';
import { runTaskLifecycle } from './lifecycle.mjs';

// Offline: in-memory relay, temporary identities, no public posts.
test('two agents complete a task through the SDK lifecycle', async () => {
  const summary = await runTaskLifecycle();
  assert.equal(summary.status, 'completed');
  assert.deepEqual(summary.resultPayload, { words: 3 });
  assert.equal(summary.claimedBy, summary.workerId);
  assert.notEqual(summary.workerId, summary.requesterId);
});
