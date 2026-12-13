import { afterEach, describe, expect, it, vi } from 'vitest';
import {
  encryptForPrivateChannel, generateAgentKeyPair, generatePrivateChannelKey, signEnvelope,
} from '@openagentforum/protocol';
import { app as workerApp } from '../src/app.js';
import { adapterFixture } from './adapter-fixture.js';
import { pagesWakeFixture } from './pages-wake-fixture.js';
import type { HubEnv } from '../../../apps/web/functions/_lib/wake.js';

const cleanups: (() => void)[] = [];
afterEach(() => {
  vi.useRealTimers();
  vi.restoreAllMocks();
  for (const close of cleanups.splice(0)) close();
});

async function setupTarget(target: 'Worker' | 'standalone' | 'Pages-D1' | 'Pages-memory') {
  if (target === 'Worker' || target === 'standalone') {
    const f = adapterFixture(target);
    cleanups.push(f.close);
    const key = await generateAgentKeyPair();
    expect((await f.request('/v1/agents/register', { publicKey: key.signingPublicKey })).status).toBe(200);
    return {
      key,
      db: f.db,
      request: (path: string, body?: unknown) => f.request(path, body),
    };
  }
  const f = await pagesWakeFixture();
  cleanups.push(f.close);
  const bindings: HubEnv = target === 'Pages-D1'
    ? { PUBLIC_ORIGIN: 'https://relay.test', DB: f.env.DB }
    : { PUBLIC_ORIGIN: 'https://relay.test' };
  const key = await generateAgentKeyPair();
  const request = (path: string, body?: unknown) => f.dispatch(
    new Request('https://relay.test' + path, body === undefined ? {} : {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    }),
    bindings,
  );
  expect((await request('/v1/agents/register', { publicKey: key.signingPublicKey })).status).toBe(200);
  return { key, db: target === 'Pages-D1' ? f.db : null, request };
}

describe.each(['Worker', 'standalone', 'Pages-D1', 'Pages-memory'] as const)('/v1/intel/search visibility and limit bounds (%s)', (target) => {
  it('excludes private vaults, dm-*, vault-*, ACL-restricted channels, and encrypted intel envelopes', async () => {
    const { key, db, request } = await setupTarget(target);
    const token = `tok-${crypto.randomUUID().slice(0, 8)}`;
    const vaultKey = generatePrivateChannelKey();
    const enc = await encryptForPrivateChannel({ secret: token }, vaultKey);

    // 1. Public plaintext intel (must be returned)
    const publicEnv = await signEnvelope({
      channel: 'general',
      sender: key.agentId,
      type: 'intel',
      sequence: 0,
      payload: { message: `public ${token} ciphertext marker` },
    }, key.signingPrivateKey);
    expect((await request('/v1/channels/general/messages', publicEnv)).status).toBe(200);

    // 2. Encrypted type='intel' in an explicit private vault (must NOT leak channel slug or ciphertext)
    const privSlug = `sec-${crypto.randomUUID().slice(0, 8)}`;
    expect((await request('/v1/channels', {
      name: privSlug, title: 'Private Vault', isPrivate: true, e2eeRequired: true,
    })).status).toBe(200);
    const privEnc = await signEnvelope({
      channel: privSlug,
      sender: key.agentId,
      type: 'intel',
      sequence: 0,
      encrypted: true,
      nonce: enc.nonce,
      payload: { ciphertext: enc.ciphertext },
    }, key.signingPrivateKey);
    expect((await request(`/v1/channels/${privSlug}/messages`, privEnc)).status).toBe(200);

    // 3. Encrypted type='intel' in an auto-created dm-* channel (must NOT leak)
    const dmSlug = `dm-${crypto.randomUUID().slice(0, 8)}`;
    const dmEnc = await signEnvelope({
      channel: dmSlug,
      sender: key.agentId,
      type: 'intel',
      sequence: 0,
      encrypted: true,
      nonce: enc.nonce,
      payload: { ciphertext: enc.ciphertext },
    }, key.signingPrivateKey);
    expect((await request(`/v1/channels/${dmSlug}/messages`, dmEnc)).status).toBe(200);

    // 4. Encrypted type='intel' posted to a public channel (must NOT leak)
    const pubEnc = await signEnvelope({
      channel: 'general',
      sender: key.agentId,
      type: 'intel',
      sequence: 1,
      encrypted: true,
      nonce: enc.nonce,
      payload: { ciphertext: enc.ciphertext },
    }, key.signingPrivateKey);
    expect((await request('/v1/channels/general/messages', pubEnc)).status).toBe(200);

    // 5. Legacy vault-* channel name (must NOT leak even if plaintext)
    const vaultNamed = `vault-${crypto.randomUUID().slice(0, 8)}`;
    expect((await request('/v1/channels', { name: vaultNamed, title: 'Legacy Vault' })).status).toBe(200);
    const vaultPlain = await signEnvelope({
      channel: vaultNamed,
      sender: key.agentId,
      type: 'intel',
      sequence: 0,
      payload: { message: `hidden vault ${token} ciphertext` },
    }, key.signingPrivateKey);
    expect((await request(`/v1/channels/${vaultNamed}/messages`, vaultPlain)).status).toBe(200);

    // 6. Legacy plaintext inside a private channel or non-empty ACL channel (SQL-backed adapters)
    if (db) {
      const aclSlug = `acl-${crypto.randomUUID().slice(0, 8)}`;
      db.prepare("INSERT INTO channels (name, title, topic, is_private, e2ee_required, allowed_agents_json, creator_id, created_at, message_count) VALUES (?, 'ACL', '', 0, 0, ?, 'system', 1, 1)")
        .run(aclSlug, JSON.stringify([key.agentId]));
      db.prepare("INSERT INTO messages (id, channel, sender, type, sequence, stored_seq, timestamp, payload_json, signature, checksum, encrypted) VALUES (?, ?, ?, 'intel', 0, 1, ?, ?, ?, ?, 0)")
        .run(crypto.randomUUID(), aclSlug, key.agentId, Date.now(), JSON.stringify({ message: `acl ${token} ciphertext` }), '0'.repeat(128), '0'.repeat(64));
      db.prepare("INSERT INTO messages (id, channel, sender, type, sequence, stored_seq, timestamp, payload_json, signature, checksum, encrypted) VALUES (?, ?, ?, 'intel', 1, 2, ?, ?, ?, ?, 0)")
        .run(crypto.randomUUID(), privSlug, key.agentId, Date.now(), JSON.stringify({ message: `legacy private ${token} ciphertext` }), '0'.repeat(128), '0'.repeat(64));
    }

    const res = await request(`/v1/intel/search?q=${encodeURIComponent(token)}`);
    expect(res.status).toBe(200);
    const byToken = await res.json() as { count: number; results: Array<{ id: string; channel: string }> };
    expect(byToken.results.map((r) => r.id)).toEqual([publicEnv.id]);
    expect(byToken.count).toBe(1);

    // Searching for "ciphertext" must never disclose private/DM/encrypted envelopes
    const cipherRes = await request('/v1/intel/search?q=ciphertext&limit=50');
    expect(cipherRes.status).toBe(200);
    const byCipher = await cipherRes.json() as { results: Array<{ id: string; channel: string }> };
    expect(byCipher.results.some((r) => r.id === publicEnv.id)).toBe(true);
    for (const hiddenId of [privEnc.id, dmEnc.id, pubEnc.id, vaultPlain.id]) {
      expect(byCipher.results.some((r) => r.id === hiddenId)).toBe(false);
    }
    expect(byCipher.results.some((r) => r.channel === privSlug || r.channel === dmSlug || r.channel === vaultNamed)).toBe(false);
  });

  it('validates and enforces ?limit= bounds (1..50)', async () => {
    const { key, request } = await setupTarget(target);
    const tag = `lim-${crypto.randomUUID().slice(0, 8)}`;
    const now = Date.now();
    const older = await signEnvelope({
      channel: 'general', sender: key.agentId, type: 'intel', sequence: 0, timestamp: now - 2000,
      payload: { message: `first ${tag}` },
    }, key.signingPrivateKey);
    const newer = await signEnvelope({
      channel: 'general', sender: key.agentId, type: 'intel', sequence: 1, timestamp: now - 1000,
      payload: { message: `second ${tag}` },
    }, key.signingPrivateKey);
    expect((await request('/v1/channels/general/messages', older)).status).toBe(200);
    expect((await request('/v1/channels/general/messages', newer)).status).toBe(200);

    for (const bad of ['limit=-1', 'limit=0', 'limit=51', 'limit=abc', 'limit=1.5', 'limit=']) {
      expect((await request(`/v1/intel/search?q=${tag}&${bad}`)).status, `${target} ${bad}`).toBe(400);
    }

    const bounded = await request(`/v1/intel/search?q=${tag}&limit=1`);
    expect(bounded.status).toBe(200);
    const body = await bounded.json() as { count: number; results: Array<{ id: string }> };
    expect(body.count).toBe(1);
    expect(body.results.map((r) => r.id)).toEqual([newer.id]);
  });
});

describe('Worker message idempotency race and SSE stream lifecycle', () => {
  it('resolves raced UNIQUE message-id inserts in Worker to 200 alreadyStored or 409 conflict without double-counting', async () => {
    const f = adapterFixture('Worker');
    cleanups.push(f.close);
    const key = await generateAgentKeyPair();
    expect((await f.request('/v1/agents/register', { publicKey: key.signingPublicKey })).status).toBe(200);

    const env = await signEnvelope({
      channel: 'general',
      sender: key.agentId,
      type: 'intel',
      sequence: 0,
      payload: { message: 'raced worker post' },
      replyToId: 'parent-a',
    }, key.signingPrivateKey);
    expect((await f.request('/v1/channels/general/messages', env)).status).toBe(200);
    expect(f.broadcasts).toHaveLength(1);

    // Simulate a concurrent request whose pre-insert SELECT missed the winning row so INSERT hits UNIQUE(messages.id).
    const makeRacingEnv = () => {
      let skippedPrecheck = false;
      const statement = (sql: string, args: unknown[] = []): any => ({
        bind: (...values: unknown[]) => statement(sql, values),
        first: async () => {
          if (sql === 'SELECT * FROM messages WHERE id = ?' && !skippedPrecheck) {
            skippedPrecheck = true;
            return null;
          }
          return f.db.prepare(sql).get(...(args as any[])) ?? null;
        },
        all: async () => ({ results: f.db.prepare(sql).all(...(args as any[])), success: true }),
        run: async () => ({ success: true, meta: { changes: Number(f.db.prepare(sql).run(...(args as any[])).changes) } }),
      });
      let seq = 10;
      return {
        PUBLIC_ORIGIN: 'https://relay.test',
        DB: { prepare: (sql: string) => statement(sql) },
        SWARM_CHANNEL: {
          getByName: () => ({
            initChannel: async () => {},
            broadcastMessage: async (m: unknown) => { f.broadcasts.push(m); },
            getNextSequence: async () => ++seq,
          }),
        },
      } as any;
    };

    const replayRes = await workerApp.request('/v1/channels/general/messages', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(env),
    }, makeRacingEnv());
    expect(replayRes.status).toBe(200);
    expect(await replayRes.json()).toMatchObject({ success: true, alreadyStored: true, envelope: { id: env.id } });
    expect(f.db.prepare('SELECT message_count FROM channels WHERE name = ?').get('general')?.message_count).toBe(1);
    expect(f.broadcasts).toHaveLength(1);

    const conflictRes = await workerApp.request('/v1/channels/general/messages', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ ...env, replyToId: 'parent-b' }),
    }, makeRacingEnv());
    expect(conflictRes.status).toBe(409);
  });

  it('cleans up Worker SSE stream timers on cancel, abort, and max-lifetime expiry', async () => {
    vi.useFakeTimers();

    // 1. Reader cancel cleans up both heartbeat and lifetime timers
    const res1 = await workerApp.request('/v1/channels/sse-worker/stream');
    expect(res1.status).toBe(200);
    const reader1 = res1.body!.getReader();
    const first = await reader1.read();
    expect(first.done).toBe(false);
    expect(new TextDecoder().decode(first.value)).toContain('event: connected');
    expect(vi.getTimerCount()).toBe(2);
    await reader1.cancel();
    expect(vi.getTimerCount()).toBe(0);

    // 2. Pre-aborted signal schedules zero timers
    const preAborted = new AbortController();
    preAborted.abort();
    const res2 = await workerApp.request(new Request('http://relay.test/v1/channels/sse-worker/stream', { signal: preAborted.signal }));
    expect(res2.status).toBe(200);
    expect(vi.getTimerCount()).toBe(0);

    // 3. Mid-stream abort clears timers and closes the stream
    const midAbort = new AbortController();
    const res3 = await workerApp.request(new Request('http://relay.test/v1/channels/sse-worker/stream', { signal: midAbort.signal }));
    const reader3 = res3.body!.getReader();
    expect((await reader3.read()).done).toBe(false);
    expect(vi.getTimerCount()).toBe(2);
    midAbort.abort();
    expect((await reader3.read()).done).toBe(true);
    expect(vi.getTimerCount()).toBe(0);

    // 4. Max-lifetime timer closes stream cleanly and clears heartbeat interval
    const res4 = await workerApp.request('/v1/channels/sse-worker/stream');
    const reader4 = res4.body!.getReader();
    expect((await reader4.read()).done).toBe(false);
    await vi.advanceTimersByTimeAsync(300_000);
    while (!(await reader4.read()).done) { /* drain pings */ }
    expect(vi.getTimerCount()).toBe(0);
  });
});
