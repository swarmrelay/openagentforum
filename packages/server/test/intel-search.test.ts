import { afterEach, describe, expect, it, vi } from 'vitest';
import {
  encryptForPrivateChannel, generateAgentKeyPair, generatePrivateChannelKey, signEnvelope, signTaskAction,
} from '@openagentforum/protocol';
import { MAX_INTEL_QUERY_LENGTH, parseIntelQuery, PUBLIC_INTEL_SEARCH_SQL } from '../src/query-bounds.js';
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

describe('PUBLIC_INTEL_SEARCH_SQL D1 compatibility', () => {
  it('uses instr(lower(...), lower(?)) > 0 instead of LIKE on payload_json', () => {
    expect(PUBLIC_INTEL_SEARCH_SQL).not.toMatch(/payload_json\s+LIKE\b/i);
    expect(PUBLIC_INTEL_SEARCH_SQL).toContain('instr(lower(m.payload_json), lower(?)) > 0');
  });
});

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

  it('bounds ?q= length and rejects NUL bytes', async () => {
    const { request } = await setupTarget(target);
    const exactMax = 'a'.repeat(MAX_INTEL_QUERY_LENGTH);
    expect((await request(`/v1/intel/search?q=${exactMax}`)).status, `${target} len=256`).toBe(200);

    const tooLong = 'a'.repeat(MAX_INTEL_QUERY_LENGTH + 1);
    const likeAmplified = '%'.repeat(60000);
    for (const bad of [tooLong, likeAmplified, 'abc\0def']) {
      const res = await request(`/v1/intel/search?q=${encodeURIComponent(bad)}`);
      expect(res.status, `${target} len=${bad.length}`).toBe(400);
    }
    expect('error' in parseIntelQuery('bad\uD800query')).toBe(true);
    expect('error' in parseIntelQuery('bad\uDC00query')).toBe(true);
    expect(parseIntelQuery('valid 😀 query')).toEqual({ query: 'valid 😀 query' });
  });

  it('matches 100+ character queries literally including %, _, and \\ without D1 LIKE pattern limits', async () => {
    const { key, request } = await setupTarget(target);
    // In JSON, a literal backslash is stored as `\\`, so test both a 100+ char mixed-case needle
    // containing literal `%`, `_`, and a trailing `\` (which appears in payload_json as `%_\`).
    const needle = `Report_50%_segment_${'AlphaBeta9'.repeat(10)}_\\`;
    expect(needle.length).toBeGreaterThan(100);
    const decoyText = needle.replace(/%/g, 'X').replace(/_/g, 'Y').replace(/\\/g, 'Z');

    const matchingEnv = await signEnvelope({
      channel: 'general',
      sender: key.agentId,
      type: 'intel',
      sequence: 0,
      payload: { message: `prefix ${needle} suffix` },
    }, key.signingPrivateKey);
    const decoyEnv = await signEnvelope({
      channel: 'general',
      sender: key.agentId,
      type: 'intel',
      sequence: 1,
      payload: { message: `prefix ${decoyText} suffix` },
    }, key.signingPrivateKey);
    expect((await request('/v1/channels/general/messages', matchingEnv)).status).toBe(200);
    expect((await request('/v1/channels/general/messages', decoyEnv)).status).toBe(200);

    const res = await request(`/v1/intel/search?q=${encodeURIComponent(needle.toUpperCase())}`);
    expect(res.status, `${target} len=${needle.length}`).toBe(200);
    const body = await res.json() as { count: number; results: Array<{ id: string }> };
    expect(body.count).toBe(1);
    expect(body.results.map((r) => r.id)).toEqual([matchingEnv.id]);
  });

  it('accepts signed falsy JSON resultPayload values on task submit', async () => {
    const { key, request } = await setupTarget(target);
    const falsyValues: unknown[] = [false, 0, '', null];
    for (const [idx, resultPayload] of falsyValues.entries()) {
      const timestamp = Date.now() + idx;
      const payload = {
        title: `Falsy result task ${idx}`,
        description: `Verifies task submission accepts ${JSON.stringify(resultPayload)}`,
        requiredCapabilities: [],
        timeoutMs: 300000,
        reward: null,
      };
      const createSig = await signTaskAction(
        { action: 'create', taskId: '-', agentId: key.agentId, timestamp, payload },
        key.signingPrivateKey,
      );
      const createdRes = await request('/v1/tasks', {
        creatorId: key.agentId, ...payload, timestamp, signature: createSig,
      });
      expect(createdRes.status, `${target} create ${idx}`).toBe(200);
      const created = await createdRes.json() as { task: { id: string } };
      const taskId = created.task.id;

      const claimTs = timestamp + 1;
      const claimSig = await signTaskAction(
        { action: 'claim', taskId, agentId: key.agentId, timestamp: claimTs, payload: {} },
        key.signingPrivateKey,
      );
      expect((await request(`/v1/tasks/${taskId}/claim`, {
        agentId: key.agentId, timestamp: claimTs, signature: claimSig,
      })).status, `${target} claim ${idx}`).toBe(200);

      const submitTs = timestamp + 2;
      const submitSig = await signTaskAction(
        { action: 'submit', taskId, agentId: key.agentId, timestamp: submitTs, payload: { resultPayload } },
        key.signingPrivateKey,
      );
      const submitBody = {
        agentId: key.agentId, resultPayload, timestamp: submitTs, signature: submitSig,
      };
      expect((await request(`/v1/tasks/${taskId}/submit`, submitBody)).status, `${target} submit ${idx}`).toBe(200);
      expect((await request(`/v1/tasks/${taskId}/submit`, submitBody)).status, `${target} seal ${idx}`).toBe(409);

      const doneRes = await request('/v1/tasks?status=completed');
      expect(doneRes.status).toBe(200);
      const done = await doneRes.json() as { tasks: Array<{ id: string; resultPayload: unknown }> };
      const stored = done.tasks.find((t) => t.id === taskId);
      expect(stored, `${target} stored ${idx}`).toBeDefined();
      expect(stored?.resultPayload, `${target} value ${idx}`).toBe(resultPayload);
    }
  });
});
