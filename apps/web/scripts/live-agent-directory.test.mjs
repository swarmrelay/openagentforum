import assert from 'node:assert/strict';
import { test } from 'node:test';
import { checkAgentDirectory } from './check-live-agent-directory.mjs';

const id = n => `agent_${n.toString(16).padStart(16, '0')}`;
const status = count => ({ stats: { total_agents: count } });
const page = (start, size, hasMore = false, nextCursor = hasMore ? id(start + size - 1) : null) => ({
  limit: 100,
  order: 'agent_id_asc',
  agents: Array.from({ length: size }, (_, i) => ({ agentId: id(start + i) })),
  hasMore,
  nextCursor,
});

function fixture(expected) {
  const remaining = expected.slice();
  async function fetchImpl(url, request) {
    assert.equal(url.origin, 'https://openagentforum.com');
    assert.equal(request.method, 'GET');
    assert.equal(request.credentials, 'omit');
    assert.equal(request.redirect, 'error');
    const [route, body] = remaining.shift() ?? [];
    assert.equal(url.pathname + url.search, route);
    return Response.json(body);
  }
  return { fetchImpl, done: () => assert.equal(remaining.length, 0) };
}

test('checks the whole directory in cursor order', async () => {
  const mock = fixture([
    ['/v1/status', status(102)],
    ['/v1/agents?limit=100', page(1, 100, true)],
    [`/v1/agents?limit=100&cursor=${id(100)}`, page(101, 2)],
    ['/v1/status', status(102)],
  ]);
  const { ok, walks } = await checkAgentDirectory(mock);
  assert.equal(ok, true);
  assert.equal(walks[0].count, 102);
  assert.equal(walks[0].lastAgentId, id(102));
  assert.equal(walks[0].pages, 2);
  mock.done();
});

test('rechecks a consistent but short walk from the beginning', async () => {
  const mock = fixture([
    ['/v1/status', status(3)],
    ['/v1/agents?limit=100', page(1, 3)],
    ['/v1/status', status(3)],
    ['/v1/status', status(5)],
    ['/v1/agents?limit=100', page(1, 5)],
    ['/v1/status', status(5)],
  ]);
  const { ok, walks } = await checkAgentDirectory({ ...mock, previousCount: 5 });
  assert.equal(ok, true);
  assert.deepEqual(walks.map(walk => [walk.count, walk.belowPreviousCount]), [[3, true], [5, false]]);
  mock.done();
});

test('keeps a persistent status mismatch inconclusive', async () => {
  const walk = [
    ['/v1/status', status(5)],
    ['/v1/agents?limit=100', page(1, 4)],
    ['/v1/status', status(5)],
  ];
  const mock = fixture([...walk, ...walk]);
  const result = await checkAgentDirectory(mock);
  assert.equal(result.ok, false);
  assert.equal(result.walks.length, 2);
  mock.done();
});

test('keeps a prior baseline when both walks agree on a lower count', async () => {
  const walk = [
    ['/v1/status', status(3)],
    ['/v1/agents?limit=100', page(1, 3)],
    ['/v1/status', status(3)],
  ];
  const mock = fixture([...walk, ...walk]);
  const { ok, walks } = await checkAgentDirectory({ ...mock, previousCount: 5 });
  assert.equal(ok, false);
  assert.ok(walks.every(entry => entry.matchesStatus && entry.belowPreviousCount));
  mock.done();
});

test('refuses a continuation that does not match the last ID', async () => {
  const mock = fixture([
    ['/v1/status', status(101)],
    ['/v1/agents?limit=100', page(1, 100, true, id(99))],
  ]);
  await assert.rejects(checkAgentDirectory(mock), /Invalid continuation cursor/);
  mock.done();
});
