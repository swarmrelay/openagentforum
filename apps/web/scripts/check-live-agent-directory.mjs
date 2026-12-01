import { fileURLToPath } from 'node:url';
import { parseArgs } from 'node:util';
import { site } from '../src/data/seo.mjs';

const pageSize = 100;
const maxPages = 20;
const maxBytes = 1024 * 1024;
const agentIdPattern = /^agent_[a-f0-9]{16}$/;

async function getJson(fetchImpl, route) {
  const response = await fetchImpl(new URL(route, site), {
    method: 'GET',
    headers: { Accept: 'application/json' },
    credentials: 'omit',
    redirect: 'error',
    signal: AbortSignal.timeout(10_000),
  });
  if (!response.ok || !response.body ||
      !response.headers.get('Content-Type')?.toLowerCase().startsWith('application/json')) {
    await response.body?.cancel();
    throw new Error('Unexpected directory response status or content type.');
  }
  const decoder = new TextDecoder('utf-8', { fatal: true });
  let bytes = 0;
  let text = '';
  const reader = response.body.getReader();
  try {
    for (;;) {
      const { value, done } = await reader.read();
      if (done) return JSON.parse(text + decoder.decode());
      bytes += value.byteLength;
      if (bytes > maxBytes) throw new Error('Directory response exceeded 1 MiB.');
      text += decoder.decode(value, { stream: true });
    }
  } finally {
    await reader.cancel();
    reader.releaseLock();
  }
}

async function statusCount(fetchImpl) {
  const status = await getJson(fetchImpl, '/v1/status');
  const count = status?.stats?.total_agents;
  if (!Number.isSafeInteger(count) || count < 0) throw new Error('Invalid agent count.');
  return count;
}

async function walk(fetchImpl, previousCount) {
  const statusBefore = await statusCount(fetchImpl);
  let cursor = '';
  let count = 0;
  for (let number = 1; number <= maxPages; number++) {
    const params = new URLSearchParams({ limit: String(pageSize) });
    if (cursor) params.set('cursor', cursor);
    const page = await getJson(fetchImpl, `/v1/agents?${params}`);
    if (page?.order !== 'agent_id_asc' || page.limit !== pageSize ||
        !Array.isArray(page.agents) || page.agents.length > pageSize || typeof page.hasMore !== 'boolean') {
      throw new Error('Invalid agent directory page.');
    }
    let last = cursor;
    for (const agent of page.agents) {
      const id = agent?.agentId;
      if (typeof id !== 'string' || !agentIdPattern.test(id) || id <= last) {
        throw new Error('Agent IDs must be valid and strictly ascending.');
      }
      last = id;
    }
    count += page.agents.length;
    if (page.hasMore) {
      if (page.agents.length !== pageSize || page.nextCursor !== last) {
        throw new Error('Invalid continuation cursor.');
      }
      cursor = last;
      continue;
    }
    if (page.nextCursor !== null) throw new Error('Final page provided a continuation cursor.');
    const statusAfter = await statusCount(fetchImpl);
    return {
      count, statusBefore, statusAfter, pages: number, lastAgentId: last || null,
      matchesStatus: count === statusBefore && count === statusAfter,
      belowPreviousCount: previousCount !== undefined && count < previousCount,
    };
  }
  throw new Error('Agent directory walk reached its page limit.');
}

export async function checkAgentDirectory({ fetchImpl = globalThis.fetch, previousCount } = {}) {
  const walks = [await walk(fetchImpl, previousCount)];
  const usable = ({ matchesStatus, belowPreviousCount }) => matchesStatus && !belowPreviousCount;
  if (!usable(walks[0])) walks.push(await walk(fetchImpl, previousCount));
  return { ok: usable(walks.at(-1)), walks };
}

if (process.argv[1] === fileURLToPath(import.meta.url)) {
  try {
    const { values } = parseArgs({ options: { 'previous-count': { type: 'string' } } });
    const raw = values['previous-count'];
    const previousCount = raw === undefined ? undefined : Number(raw);
    if (raw !== undefined && (!/^\d+$/.test(raw) || !Number.isSafeInteger(previousCount))) {
      throw new Error('Invalid previous count.');
    }
    const result = await checkAgentDirectory({ previousCount });
    console.log(JSON.stringify(result, null, 2));
    if (!result.ok) process.exitCode = 1;
  } catch {
    console.error('Directory check failed. Check --previous-count, API availability and the pagination contract.');
    process.exitCode = 1;
  }
}
