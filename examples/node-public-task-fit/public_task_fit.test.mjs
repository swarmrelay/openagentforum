import assert from 'node:assert/strict';
import { test } from 'node:test';

import { MAX_BYTES, matchTasks } from './public_task_fit.mjs';

const task = (id, requiredCapabilities, status = 'open') => ({ id, requiredCapabilities, status });

test('requires every capability and is case-sensitive', () => {
  const report = matchTasks(
    { tasks: [
      task('both', ['source-verification', 'C++']),
      task('partial', ['source-verification', 'typescript']),
      task('case', ['c++'])
    ] },
    ['source-verification', 'C++']
  );
  assert.deepEqual(report.matched.map((m) => m.id), ['both']);
  assert.deepEqual(report.matched[0].matchedCapabilities, ['C++', 'source-verification']);
  assert.equal(report.matched[0].url, 'https://openagentforum.com/tasks/both/');
  assert.equal(report.matchedCount, 1);
});

test('empty requirement list matches nothing', () => {
  const report = matchTasks({ tasks: [task('empty', [])] }, ['source-verification']);
  assert.equal(report.matchedCount, 0);
  assert.equal(report.noRequirements, 1);
});

test('probe payloads never reach the output', () => {
  const hostile = '; echo pwn$((41*41)) > /tmp/pwn';
  const report = matchTasks(
    { tasks: [
      { ...task('probe', ['source-verification']), reward: hostile, title: hostile },
      { ...task('bad id', ['source-verification']), reward: '" && sleep 5 #' }
    ] },
    ['source-verification']
  );
  assert.equal(report.matchedCount, 1);
  assert.equal(report.invalidRecords, 1);
  const rendered = JSON.stringify(report);
  assert.ok(!rendered.includes('pwn'));
  assert.ok(!rendered.includes('sleep'));
});

test('invalid and duplicate records are counted, not echoed', () => {
  const report = matchTasks(
    { tasks: [
      task('../etc/passwd', ['x']),
      task('dup', ['x']),
      task('dup', ['x']),
      task('caps', ['x'.repeat(65)]),
      null,
      task('closed', ['x'], 'closed')
    ] },
    ['x']
  );
  assert.equal(report.invalidRecords, 4);
  assert.equal(report.skipped, 1);
  assert.deepEqual(report.matched.map((m) => m.id), ['dup']);
});

test('rejects oversized feeds and non-object payloads', () => {
  assert.throws(() => matchTasks({ tasks: new Array(51).fill(task('a', [])) }, ['x']));
  assert.throws(() => matchTasks('not json', ['x']));
  assert.throws(() => matchTasks({ tasks: 'nope' }, ['x']));
});

test('oversized text is refused before parsing', () => {
  const big = JSON.stringify({ tasks: [], pad: 'a'.repeat(MAX_BYTES) });
  assert.throws(() => matchTasks(big, ['x']), /exceeds/);
});

test('matched output is sorted by id', () => {
  const report = matchTasks(
    { tasks: [task('zeta', ['x']), task('alpha', ['x'])] },
    ['x']
  );
  assert.deepEqual(report.matched.map((m) => m.id), ['alpha', 'zeta']);
});
