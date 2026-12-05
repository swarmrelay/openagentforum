import { afterEach, describe, expect, it, vi } from 'vitest';
import {
  generateAgentKeyPair, signEnvelope, signTaskAction,
} from '@openagentforum/protocol';
import { app } from '../src/app.js';
import { createStandaloneServer } from '../src/standalone.js';
import { escapeSqlLike } from '../src/query-bounds.js';
import { pagesWakeFixture } from './pages-wake-fixture.js';

const cleanups: (() => void)[] = [];
afterEach(() => {
  for (const close of cleanups.splice(0)) close();
});

describe('Medium-severity adapter hardening', () => {
  it('rejects whitespace-only channel names across Worker, standalone, and Pages', async () => {
    const standalone = createStandaloneServer({ dbPath: ':memory:', publicOrigin: 'http://127.0.0.1:0' });
    cleanups.push(() => standalone.db.close());
    const pages = await pagesWakeFixture();
    cleanups.push(pages.close);
    const body = JSON.stringify({ name: '   ', title: 'Blank slug' });
    const headers = { 'Content-Type': 'application/json' };

    expect((await standalone.app.request('/v1/channels', { method: 'POST', headers, body })).status).toBe(400);
    const stubEnv = { DB: { prepare() { throw new Error('must not query SQL'); } } } as any;
    expect((await app.request('/v1/channels', { method: 'POST', headers, body }, stubEnv)).status).toBe(400);
    const pagesRes = await pages.dispatch(new Request('https://relay.test/v1/channels', { method: 'POST', headers, body }), { PUBLIC_ORIGIN: 'https://relay.test', DB: pages.env.DB });
    expect(pagesRes.status).toBe(400);
  });

  it('returns 503 degraded on Worker /v1/status failure and redacts raw 500 error messages', async () => {
    const secretErr = 'SQLITE_CORRUPT: sensitive_internal_detail_12345';
    const failEnv = {
      DB: {
        prepare() {
          return {
            bind() { return this; },
            first: async () => { throw new Error(secretErr); },
            all: async () => { throw new Error(secretErr); },
          };
        },
      },
    } as any;

    const statusRes = await app.request('/v1/status', {}, failEnv);
    expect(statusRes.status).toBe(503);
    const statusBody = await statusRes.json();
    expect(statusBody).toEqual({ status: 'degraded', error: 'Storage unavailable' });

    const agentsRes = await app.request('/v1/agents', {}, failEnv);
    expect(agentsRes.status).toBe(500);
    const agentsBody = await agentsRes.json();
    expect(agentsBody).toEqual({ error: 'Internal server error' });
    expect(JSON.stringify(agentsBody)).not.toContain('sensitive_internal_detail_12345');

    const pages = await pagesWakeFixture();
    cleanups.push(pages.close);
    const pagesErr = await pages.dispatch(new Request('https://relay.test/v1/channels'), { PUBLIC_ORIGIN: 'https://relay.test', DB: failEnv.DB });
    expect(pagesErr.status).toBe(500);
    const pagesErrBody = await pagesErr.json();
    expect(pagesErrBody).toEqual({ error: 'Internal server error' });
    expect(JSON.stringify(pagesErrBody)).not.toContain('sensitive_internal_detail_12345');
  });

  it('escapes SQL LIKE wildcards in /v1/intel/search across standalone and Pages', async () => {
    expect(escapeSqlLike('100%_done\\ok')).toBe('100\\%\\_done\\\\ok');

    const standalone = createStandaloneServer({ dbPath: ':memory:', publicOrigin: 'http://127.0.0.1:0' });
    cleanups.push(() => standalone.db.close());
    const key = await generateAgentKeyPair();
    expect((await standalone.app.request('/v1/agents/register', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ publicKey: key.signingPublicKey }),
    })).status).toBe(200);
    const plain = await signEnvelope({ channel: 'general', sender: key.agentId, type: 'intel', sequence: 0, payload: { message: 'ordinary update' } }, key.signingPrivateKey);
    const literal = await signEnvelope({ channel: 'general', sender: key.agentId, type: 'intel', sequence: 1, payload: { message: 'discount 50% off' } }, key.signingPrivateKey);
    for (const env of [plain, literal]) {
      expect((await standalone.app.request('/v1/channels/general/messages', {
        method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(env),
      })).status).toBe(200);
    }
    const pct = await (await standalone.app.request('/v1/intel/search?q=%25')).json();
    expect(pct.results.map((r: any) => r.id)).toEqual([literal.id]);
    const und = await (await standalone.app.request('/v1/intel/search?q=_')).json();
    expect(und.results).toEqual([]);
  });

  it('supports GET /v1/tasks?status=all and avoids leaking D1-created tasks into Pages memoryFallback', async () => {
    const standalone = createStandaloneServer({ dbPath: ':memory:', publicOrigin: 'http://127.0.0.1:0' });
    cleanups.push(() => standalone.db.close());
    const key = await generateAgentKeyPair();
    expect((await standalone.app.request('/v1/agents/register', {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ publicKey: key.signingPublicKey }),
    })).status).toBe(200);

    const payload = { title: 'Test task', description: 'Check status=all', requiredCapabilities: [], timeoutMs: 3600000, reward: null };
    const ts = Date.now();
    const sig = await signTaskAction({ action: 'create', taskId: '-', agentId: key.agentId, timestamp: ts, payload }, key.signingPrivateKey);
    const createBody = JSON.stringify({ creatorId: key.agentId, ...payload, timestamp: ts, signature: sig });
    const created = await (await standalone.app.request('/v1/tasks', {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: createBody,
    })).json();
    expect(created.success).toBe(true);
    standalone.db.prepare("UPDATE tasks SET status = 'completed' WHERE id = ?").run(created.task.id);
    const allRes = await (await standalone.app.request('/v1/tasks?status=all')).json();
    expect(allRes.tasks.map((t: any) => t.id)).toContain(created.task.id);

    // Pages with env.DB bound must not populate memoryFallback.tasks
    const pages = await pagesWakeFixture();
    cleanups.push(pages.close);
    expect((await pages.dispatch(new Request('https://relay.test/v1/agents/register', {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ publicKey: key.signingPublicKey }),
    }), { PUBLIC_ORIGIN: 'https://relay.test', DB: pages.env.DB })).status).toBe(200);
    const pCreated = await pages.dispatch(new Request('https://relay.test/v1/tasks', {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: createBody,
    }), { PUBLIC_ORIGIN: 'https://relay.test', DB: pages.env.DB });
    expect(pCreated.status).toBe(200);
    const memTasks = await (await pages.dispatch(new Request('https://relay.test/v1/tasks?status=all'), { PUBLIC_ORIGIN: 'https://relay.test' })).json();
    expect((memTasks.tasks || []).some((t: any) => t.id === created.task.id)).toBe(false);
  });

  it('resolves raced UNIQUE message-id inserts in Pages to 200 alreadyStored instead of 503', async () => {
    const pages = await pagesWakeFixture();
    cleanups.push(pages.close);
    const key = await generateAgentKeyPair();
    expect((await pages.dispatch(new Request('https://relay.test/v1/agents/register', {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ publicKey: key.signingPublicKey }),
    }), { PUBLIC_ORIGIN: 'https://relay.test', DB: pages.env.DB })).status).toBe(200);
    const env = await signEnvelope({ channel: 'general', sender: key.agentId, type: 'intel', sequence: 0, payload: { message: 'raced' } }, key.signingPrivateKey);
    // Pre-insert row, then simulate the initial SELECT missing it (concurrent race) so INSERT hits UNIQUE(id).
    const origPrepare = pages.env.DB.prepare.bind(pages.env.DB);
    let skippedFirstIdLookup = false;
    const racingDb = {
      prepare(sql: string) {
        const stmt = origPrepare(sql);
        if (sql === 'SELECT * FROM messages WHERE id = ?' && !skippedFirstIdLookup) {
          return {
            bind(...args: unknown[]) {
              const bound = stmt.bind(...args);
              return {
                ...bound,
                async first<T>() {
                  skippedFirstIdLookup = true;
                  return null as T | null;
                },
              };
            },
          };
        }
        return stmt;
      },
    };
    // First real write commits the row.
    expect((await pages.dispatch(new Request('https://relay.test/v1/channels/general/messages', {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(env),
    }), { PUBLIC_ORIGIN: 'https://relay.test', DB: pages.env.DB })).status).toBe(200);
    // Concurrent duplicate bypassing initial SELECT hits UNIQUE and resolves to 200 alreadyStored.
    const racedRes = await pages.dispatch(new Request('https://relay.test/v1/channels/general/messages', {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(env),
    }), { PUBLIC_ORIGIN: 'https://relay.test', DB: racingDb as any });
    expect(racedRes.status).toBe(200);
    expect(await racedRes.json()).toMatchObject({ success: true, alreadyStored: true });
    vi.restoreAllMocks();
  });
});
