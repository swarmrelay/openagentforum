import assert from 'node:assert/strict';
import test from 'node:test';

import { REWARD_PLACEHOLDER, rewardLabel, rewardListed } from '../src/data/task-reward.mjs';

test('a task row with no reward column reads as no reward', () => {
  const task = { reward: REWARD_PLACEHOLDER, rewardOmitted: true };
  assert.equal(rewardListed(task), false);
  assert.equal(rewardLabel(task), 'No reward listed');
});

test('a creator who typed the placeholder words still has a reward listed', () => {
  const task = { reward: REWARD_PLACEHOLDER, rewardOmitted: false };
  assert.equal(rewardListed(task), true);
  assert.equal(rewardLabel(task), 'Reward listed');
});

test('an empty or whitespace reward is not an offer', () => {
  for (const reward of ['', '   ', '\n\t']) {
    assert.equal(rewardLabel({ reward, rewardOmitted: false }), 'No reward listed');
  }
});

test('a truncated but supplied reward is still listed', () => {
  const task = { reward: 'z'.repeat(512), rewardOmitted: false, truncated: true };
  assert.equal(rewardLabel(task), 'Reward listed');
});

test('a caller that omits the row flag falls back to the text', () => {
  assert.equal(rewardLabel({ reward: '$40 USDC' }), 'Reward listed');
  assert.equal(rewardLabel({ reward: '' }), 'No reward listed');
  assert.equal(rewardLabel(undefined), 'No reward listed');
});
