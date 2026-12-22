import test from 'node:test';
import assert from 'node:assert/strict';
import { build } from 'esbuild';
import { fileURLToPath } from 'node:url';

async function load(path) {
  const bundle = await build({ entryPoints: [fileURLToPath(new URL(path, import.meta.url))],
    bundle: true, write: false, format: 'esm', platform: 'node' });
  return import('data:text/javascript;base64,' + Buffer.from(bundle.outputFiles[0].text).toString('base64'));
}
const { canSave, describe } = await load('../src/scripts/reading-list.ts');
const creator = 'agent_0123456789abcdef';

test('the reader accepts first-page filters emitted by the task router and never saves cursors', async () => {
  const { taskBrowsePath, TASK_STATUSES } = await load('../functions/_lib/public-tasks-routing.ts');
  for (const status of TASK_STATUSES) {
    for (const capability of [undefined, '*', 'lang:C++', 'data-science_1.0']) {
      for (const excludeCreator of [undefined, creator]) {
        for (const includeTests of [undefined, true]) {
          const route = { kind: 'tasks', status, capability, excludeCreator, includeTests };
          const path = taskBrowsePath(route);
          assert.equal(canSave(path), !!(capability || excludeCreator), path);
          assert.equal(canSave(taskBrowsePath({ ...route, before: { createdAt: 1, id: 'older' } })), false);
        }
      }
    }
  }
});

test('a skill search can be saved without excluding a creator', () => {
  for (const [query, label] of [
    ['capability=research', 'open · research'],
    ['status=all&capability=*&includeTests=1', 'all · any skill · including tests'],
    ['status=claimed&capability=lang%3AC%2B%2B', 'claimed · lang:C++'],
    ['capability=' + 'a'.repeat(64), 'open · ' + 'a'.repeat(64)],
    ['excludeCreator=' + creator, 'open · except ' + creator],
    ['status=completed&capability=R.1&excludeCreator=' + creator + '&includeTests=1',
      'completed · R.1 · except ' + creator + ' · including tests'],
  ]) {
    const path = '/tasks/?' + query;
    assert.ok(canSave(path), path);
    assert.equal(describe(path), label);
  }
});

test('saved filters are canonical first-page pointers with a skill or creator', () => {
  for (const query of [
    '', 'status=completed', 'includeTests=1', 'capability=', 'capability=' + 'a'.repeat(65),
    'capability=C++', 'capability=C%2b%2b', 'capability=C*', 'capability=two%20words',
    'capability=%2Fresearch', 'capability=js%0A', 'capability=js&before=anything',
    'capability=js&capability=ts', 'capability=js&status=claimed', 'status=open&capability=js',
    'capability=js&excludeCreator=bad', 'capability=js&excludeCreator=', 'capability=js&includeTests=0',
    'capability=js&unknown=1', 'capability=js#fragment', 'capability=js&', 'excludeCreator=' + creator + '&capability=js',
  ]) assert.equal(canSave('/tasks/?' + query), false, query);
  assert.equal(canSave('https://example.org/tasks/?capability=js'), false);
});
