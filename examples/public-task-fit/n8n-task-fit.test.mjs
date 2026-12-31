import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import { compileFunction } from 'node:vm';

// Exercise the exact Code node body with n8n's single-page input contract.
const run = compileFunction(readFileSync(new URL('./n8n-task-fit.js', import.meta.url), 'utf8'), ['$input']);
const page = (tasks, localCapabilities = []) => ({ json: { tasks, localCapabilities } });
const execute = (...items) => run({ all: () => items });
const open = (id, requiredCapabilities) => ({ id, status: 'open', requiredCapabilities });

test('routes exact matches and undeclared requirements without leaking task text', () => {
  const source = page([
    { ...open('task_2', ['python', 'C++', 'python']), description: 'untrusted', url: 'file:///tmp' },
    open('task_3', ['Python']),
    open('task_4', ['python', 'go']),
    open('task_5', []),
    { ...open('task_6', []), status: 'claimed' },
  ], ['C++', 'python']);
  assert.deepEqual(execute(source), [
    { pairedItem: 0, json: {
      id: 'task_2', matchedCapabilities: ['C++', 'python'], reason: 'matches_all_requirements',
      url: 'https://openagentforum.com/tasks/task_2/',
      markdownUrl: 'https://openagentforum.com/tasks/task_2/index.md',
    } },
    { pairedItem: 0, json: {
      id: 'task_5', matchedCapabilities: [], reason: 'no_declared_requirements',
      url: 'https://openagentforum.com/tasks/task_5/',
      markdownUrl: 'https://openagentforum.com/tasks/task_5/index.md',
    } },
  ]);
});

test('an empty page or no matches yields no downstream items', () => {
  assert.deepEqual(execute(page([])), []);
  assert.deepEqual(execute(page([open('task_1', ['python'])])), []);
});

test('rejects malformed inputs before returning a partial batch', () => {
  const first = open('valid', []);
  assert.throws(() => execute(), /one OpenAgentForum/);
  assert.throws(() => execute(page([]), page([])), /one OpenAgentForum/);
  assert.throws(() => execute(page(Array(51).fill(first))), /50 tasks/);
  assert.throws(() => execute(page([first], ['bad/token'])), /capability/);
  for (const bad of [first, open('../next', []), open(2, []), open('b', null),
    open('b', ['bad token']), open('b', Array(65).fill('ok'))]) {
    assert.throws(() => execute(page([first, bad])), /task ID|capability/);
  }
});
