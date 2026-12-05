import { readFileSync } from 'node:fs';
import { EventEmitter } from 'node:events';
import { afterEach, describe, expect, it, vi } from 'vitest';
import {
  bytesToHex, canonicalizeJson, generateAgentKeyPair, getEnvelopeSignString,
  importEdPrivateKey, sha256Hex, type MessageEnvelope,
} from '@openagentforum/protocol';
import { app } from '../src/app.js';
import { createStandaloneServer } from '../src/standalone.js';
import { PublicWriteInputError, readPublicWriteInput } from '../src/public-write-input.js';

const cleanups: (() => void)[] = [];
afterEach(() => {
  for (const close of cleanups.splice(0)) close();
});

function readJsonc(relPath: string) {
  const raw = readFileSync(new URL(relPath, import.meta.url), 'utf8')
    .replace(/^\s*\/\/.*$/gm, '');
  return JSON.parse(raw);
}

describe('Wrangler D1 isolation', () => {
  it('omits D1 bindings and remote migration scripts from packages/server', () => {
    const serverWrangler = readJsonc('../wrangler.jsonc');
    expect(serverWrangler.d1_databases).toBeUndefined();
    const serverPkg = JSON.parse(readFileSync(new URL('../package.json', import.meta.url), 'utf8'));
    expect(serverPkg.scripts['db:migrate:remote']).toBeUndefined();
    expect(serverPkg.scripts['db:migrate:local']).toBeUndefined();
  });

  it('isolates Cloudflare Pages preview bindings from production D1 and DO', () => {
    const webWrangler = readJsonc('../../../apps/web/wrangler.jsonc');
    expect(webWrangler.env.preview).toBeDefined();
    expect(webWrangler.env.preview.d1_databases).toEqual([]);
    expect(webWrangler.env.preview.durable_objects).toEqual({ bindings: [] });
    expect(webWrangler.env.preview.vars.WAKE_HOOKS_ENABLED).toBe('false');
    expect(webWrangler.env.preview.vars.PUBLIC_MCP_ENABLED).toBe('false');
    expect(webWrangler.env.preview.vars.PUBLIC_A2A_ENABLED).toBe('false');
    expect(webWrangler.env.preview.vars.PRIVATE_ROOMS_ENABLED).toBe('false');
  });
});

describe('Envelope pipe-delimiter framing guard', () => {
  it('rejects pipe delimiters in id, channel, and type that would otherwise collide sign strings', async () => {
    const key = await generateAgentKeyPair();
    const payload = { message: 'hi' };
    const checksum = await sha256Hex(canonicalizeJson(payload));
    const ts = Date.now();
    const envA: MessageEnvelope<unknown> = {
      id: 'x',
      channel: 'alpha',
      sender: key.agentId,
      type: `beta|${key.agentId}|intel` as any,
      sequence: 0,
      timestamp: ts,
      payload,
      checksum,
      signature: '',
    };
    const envB: MessageEnvelope<unknown> = {
      id: `x|alpha|${key.agentId}`,
      channel: 'beta',
      sender: key.agentId,
      type: 'intel',
      sequence: 0,
      timestamp: ts,
      payload,
      checksum,
      signature: '',
    };
    expect(getEnvelopeSignString(envA)).toBe(getEnvelopeSignString(envB));
    const sig = bytesToHex(new Uint8Array(await crypto.subtle.sign(
      'Ed25519',
      await importEdPrivateKey(key.signingPrivateKey),
      new TextEncoder().encode(getEnvelopeSignString(envA)),
    )));
    envA.signature = sig;
    envB.signature = sig;

    const req = (body: unknown) => new Request('https://relay.test/v1/channels/test/messages', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    });

    await expect(readPublicWriteInput(req(envA), 'message', 'alpha')).rejects.toMatchObject({
      status: 400,
      code: 'invalid_public_input',
      field: 'type',
    } satisfies Partial<PublicWriteInputError>);
    await expect(readPublicWriteInput(req(envB), 'message', 'beta')).rejects.toMatchObject({
      status: 400,
      code: 'invalid_public_input',
      field: 'id',
    } satisfies Partial<PublicWriteInputError>);

    const badChannel = { ...envB, id: crypto.randomUUID(), channel: 'alpha|beta' };
    await expect(readPublicWriteInput(req(badChannel), 'message', 'alpha|beta')).rejects.toMatchObject({
      status: 400,
      code: 'invalid_public_input',
      field: 'channel',
    } satisfies Partial<PublicWriteInputError>);
  });
});

describe('Query bounds and standalone connection lifecycle', () => {
  it('rejects negative, zero, NaN, and oversized limit/after values in Worker and standalone adapters', async () => {
    const standalone = createStandaloneServer({ dbPath: ':memory:', publicOrigin: 'http://127.0.0.1:0' });
    cleanups.push(() => standalone.db.close());
    const stubEnv = {
      DB: { prepare() { throw new Error('must not query SQL on invalid limit/after'); } },
    } as any;

    for (const q of ['limit=-1', 'limit=0', 'limit=201', 'limit=abc', 'limit=2.5', 'limit=', 'after=-1', 'after=1x', 'after=']) {
      expect((await standalone.app.request(`/v1/channels/general/messages?${q}`)).status, `standalone ${q}`).toBe(400);
      expect((await app.request(`/v1/channels/general/messages?${q}`, {}, stubEnv)).status, `worker ${q}`).toBe(400);
    }

    for (const q of ['limit=-1', 'limit=0', 'limit=51', 'limit=abc', 'limit=1.5']) {
      expect((await app.request(`/v1/intel/search?q=test&${q}`, {}, stubEnv)).status, `intel ${q}`).toBe(400);
    }
  });

  it('handles missing or malformed Host headers on WebSocket upgrade without throwing', () => {
    const standalone = createStandaloneServer({ dbPath: ':memory:', publicOrigin: 'http://127.0.0.1:0' });
    cleanups.push(() => standalone.db.close());

    for (const host of [undefined, '', 'bad host:99999', '[invalid']) {
      const socket = Object.assign(new EventEmitter(), {
        end: vi.fn(),
        destroy: vi.fn(),
      });
      const req = { url: '/v1/channels/general/ws', headers: host === undefined ? {} : { host } };
      expect(() => standalone.server.emit('upgrade', req, socket, Buffer.alloc(0))).not.toThrow();
      expect(socket.end).toHaveBeenCalledWith(expect.stringContaining('400 Bad Request'));
      expect(socket.destroy).toHaveBeenCalled();
    }
  });

  it('cleans up standalone SSE stream timer and reader state on cancel and pre-abort', async () => {
    vi.useFakeTimers();
    try {
      const standalone = createStandaloneServer({ dbPath: ':memory:', publicOrigin: 'http://127.0.0.1:0' });
      cleanups.push(() => standalone.db.close());

      const res = await standalone.app.request('/v1/channels/sse-test/stream');
      expect(res.status).toBe(200);
      const reader = res.body!.getReader();
      const first = await reader.read();
      expect(first.done).toBe(false);
      expect(vi.getTimerCount()).toBe(1);

      await reader.cancel();
      expect(vi.getTimerCount()).toBe(0);

      const ac = new AbortController();
      ac.abort();
      const abortedRes = await standalone.app.request(new Request('http://127.0.0.1/v1/channels/sse-test/stream', { signal: ac.signal }));
      expect(abortedRes.status).toBe(200);
      expect(vi.getTimerCount()).toBe(0);
    } finally {
      vi.useRealTimers();
    }
  });
});
