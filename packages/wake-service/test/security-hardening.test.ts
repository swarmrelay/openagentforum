import { execFileSync } from 'node:child_process';
import { EventEmitter, once } from 'node:events';
import { chmodSync, mkdtempSync, rmSync, writeFileSync } from 'node:fs';
import { request as httpRequest, type ClientRequest, type IncomingMessage } from 'node:http';
import type { request as httpsRequest, RequestOptions } from 'node:https';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { exceedsJsonDepth, MAX_JSON_DEPTH, parseJob, type DeliveryJob, type DeliveryResult } from '../src/job.js';
import type { AttemptLedger, Reservation } from '../src/ledger.js';
import { createPullControl, type ControlRequest } from '../src/pull-control.js';
import { cleanResult } from '../src/pull-protocol.js';
import { createWakeService } from '../src/service.js';
import { protectedStateFile, readStateConfig } from '../src/state-files.js';
import { deliverWith, pinnedOptions } from '../src/transport.js';
import { HUB, TOKEN, makeJob } from './fixtures.js';

const cleanups: Array<() => Promise<void> | void> = [];
afterEach(async () => {
  vi.restoreAllMocks();
  for (const fn of cleanups.splice(0).reverse()) await fn();
});

function fakeResponse(opts: {
  statusCode?: number;
  headers?: Record<string, string>;
  complete?: boolean;
}) {
  const res = Object.assign(new EventEmitter(), {
    statusCode: opts.statusCode,
    headers: opts.headers ?? {},
    complete: opts.complete ?? true,
    destroyed: false,
    destroy() {
      this.destroyed = true;
      return this;
    },
  });
  return res;
}

function fakeClientRequest() {
  const req = Object.assign(new EventEmitter(), {
    destroyed: false,
    ended: false,
    destroy() {
      this.destroyed = true;
      return this;
    },
    end() {
      this.ended = true;
      return this;
    },
  });
  return req;
}

describe('job validation & JSON depth hardening', () => {
  it('enforces JSON nesting depth bounds and fails closed on invalid maxDepth', () => {
    expect(exceedsJsonDepth('['.repeat(MAX_JSON_DEPTH) + ']'.repeat(MAX_JSON_DEPTH))).toBe(false);
    expect(exceedsJsonDepth('['.repeat(MAX_JSON_DEPTH + 1) + ']'.repeat(MAX_JSON_DEPTH + 1))).toBe(true);
    expect(exceedsJsonDepth(JSON.stringify({ x: '['.repeat(100) + '\\"\\\\' + '{'.repeat(100) }))).toBe(false);
    expect(exceedsJsonDepth('}'.repeat(10) + '{'.repeat(MAX_JSON_DEPTH + 1))).toBe(true);
    expect(exceedsJsonDepth('{}', Number.NaN)).toBe(true);
    expect(exceedsJsonDepth('{}', -1)).toBe(true);
  });

  it('rejects non-finite/NaN/negative now so freshness checks cannot be bypassed', async () => {
    const job = await makeJob();
    for (const badNow of [Number.NaN, Number.POSITIVE_INFINITY, Number.NEGATIVE_INFINITY, -1, -0, 1.5, '123' as unknown as number]) {
      expect(await parseJob(job, HUB, badNow)).toBeNull();
    }
  });

  it('rejects non-canonical hubs, negative/-0 sentAt, and non-plain objects', async () => {
    const job = await makeJob();
    for (const badHub of ['', 'http://openagentforum.com', `${HUB}/`, 'https://user:pass@openagentforum.com', 'not-a-url']) {
      expect(await parseJob(job, badHub, job.body.sentAt)).toBeNull();
    }
    expect(await parseJob({ ...job, body: { ...job.body, sentAt: -0 } }, HUB, 0)).toBeNull();
    expect(await parseJob({ ...job, body: { ...job.body, sentAt: -10 } }, HUB, 0)).toBeNull();

    class CustomJob {
      jobId = job.jobId;
      url = job.url;
      secret = job.secret;
      body = job.body;
    }
    expect(await parseJob(new CustomJob(), HUB, job.body.sentAt)).toBeNull();
  });
});

describe('transport protocol, truncation, header, and cleanup hardening', () => {
  it('sends Accept-Encoding: identity in pinnedOptions', () => {
    const opts = pinnedOptions(new URL('https://hooks.example.net/wake'), '8.8.8.8', 'a'.repeat(64), 'hook_0123456789abcdef', 100);
    expect((opts.headers as Record<string, unknown>)['Accept-Encoding']).toBe('identity');
  });

  it('maps non-final (<200) and out-of-range (>599) status codes to retryable network_error matching cleanResult', async () => {
    const job = await makeJob();
    for (const statusCode of [undefined, 0, 100, 103, 600]) {
      const req = fakeClientRequest();
      const res = fakeResponse({ statusCode });
      const send = vi.fn((_opts: RequestOptions, cb: (r: IncomingMessage) => void) => {
        queueMicrotask(() => cb(res as unknown as IncomingMessage));
        return req as unknown as ClientRequest;
      });
      const result = await deliverWith(job, async () => ['8.8.8.8'], send as unknown as typeof httpsRequest);
      expect(result).toEqual({ ok: false, code: 'network_error', retryable: true });
      expect(cleanResult(result, 'verify')).toEqual(result);
      expect(res.destroyed).toBe(true);
      expect(req.destroyed).toBe(true);
    }
  });

  it('rejects oversized or malformed Content-Length immediately and destroys request/response', async () => {
    const job = await makeJob();
    for (const contentLength of ['1025', '9999999', 'not-a-number', '-1']) {
      const req = fakeClientRequest();
      const res = fakeResponse({ statusCode: 200, headers: { 'content-length': contentLength } });
      const send = vi.fn((_opts: RequestOptions, cb: (r: IncomingMessage) => void) => {
        queueMicrotask(() => cb(res as unknown as IncomingMessage));
        return req as unknown as ClientRequest;
      });
      const result = await deliverWith(job, async () => ['8.8.8.8'], send as unknown as typeof httpsRequest);
      expect(result).toEqual({ ok: false, code: 'response_too_large', retryable: false, status: 200 });
      expect(res.destroyed).toBe(true);
      expect(req.destroyed).toBe(true);
    }
  });

  it('rejects non-identity Content-Encoding, invalid UTF-8, deeply nested JSON, and excessive chunks on verify', async () => {
    const job = await makeJob();

    // Non-identity Content-Encoding
    {
      const req = fakeClientRequest();
      const res = fakeResponse({ statusCode: 200, headers: { 'content-encoding': 'gzip' } });
      const send = vi.fn((_opts: RequestOptions, cb: (r: IncomingMessage) => void) => {
        queueMicrotask(() => cb(res as unknown as IncomingMessage));
        return req as unknown as ClientRequest;
      });
      const result = await deliverWith(job, async () => ['8.8.8.8'], send as unknown as typeof httpsRequest);
      expect(result).toEqual({ ok: false, code: 'invalid_verification', retryable: false, status: 200 });
    }

    // Invalid UTF-8 bytes
    {
      const req = fakeClientRequest();
      const res = fakeResponse({ statusCode: 200 });
      const send = vi.fn((_opts: RequestOptions, cb: (r: IncomingMessage) => void) => {
        queueMicrotask(() => {
          cb(res as unknown as IncomingMessage);
          res.emit('data', Buffer.from([0xff, 0xfe]));
          res.emit('end');
        });
        return req as unknown as ClientRequest;
      });
      const result = await deliverWith(job, async () => ['8.8.8.8'], send as unknown as typeof httpsRequest);
      expect(result).toEqual({ ok: false, code: 'invalid_verification', retryable: false, status: 200 });
    }

    // Deeply nested JSON
    {
      const req = fakeClientRequest();
      const res = fakeResponse({ statusCode: 200 });
      const send = vi.fn((_opts: RequestOptions, cb: (r: IncomingMessage) => void) => {
        queueMicrotask(() => {
          cb(res as unknown as IncomingMessage);
          res.emit('data', Buffer.from('['.repeat(MAX_JSON_DEPTH + 2) + ']'.repeat(MAX_JSON_DEPTH + 2)));
          res.emit('end');
        });
        return req as unknown as ClientRequest;
      });
      const result = await deliverWith(job, async () => ['8.8.8.8'], send as unknown as typeof httpsRequest);
      expect(result).toEqual({ ok: false, code: 'invalid_verification', retryable: false, status: 200 });
    }

    // Tiny-chunk flood (> 1024 zero-byte chunks)
    {
      const req = fakeClientRequest();
      const res = fakeResponse({ statusCode: 200 });
      const send = vi.fn((_opts: RequestOptions, cb: (r: IncomingMessage) => void) => {
        queueMicrotask(() => {
          cb(res as unknown as IncomingMessage);
          for (let i = 0; i < 1030; i++) res.emit('data', Buffer.alloc(0));
        });
        return req as unknown as ClientRequest;
      });
      const result = await deliverWith(job, async () => ['8.8.8.8'], send as unknown as typeof httpsRequest);
      expect(result).toEqual({ ok: false, code: 'response_too_large', retryable: false, status: 200 });
    }
  });

  it('fails immediately on prematurely closed/truncated responses instead of hanging or reporting delivered', async () => {
    const verifyJob = await makeJob();
    const { nonce: _nonce, ...wakeBase } = verifyJob.body;
    const wakeJob: DeliveryJob = {
      ...verifyJob,
      body: { ...wakeBase, kind: 'wake', channel: 'general', storedSeq: 1, envelopeId: verifyJob.jobId, sender: 'agent_ffffffffffffffff', type: 'intel', mentioned: false },
    };

    for (const event of ['close', 'end'] as const) {
      const req = fakeClientRequest();
      const res = fakeResponse({ statusCode: 200, complete: false });
      const send = vi.fn((_opts: RequestOptions, cb: (r: IncomingMessage) => void) => {
        queueMicrotask(() => {
          cb(res as unknown as IncomingMessage);
          res.emit(event);
        });
        return req as unknown as ClientRequest;
      });
      const started = performance.now();
      const result = await deliverWith(wakeJob, async () => ['8.8.8.8'], send as unknown as typeof httpsRequest);
      expect(result).toEqual({ ok: false, code: 'network_error', retryable: true });
      expect(performance.now() - started).toBeLessThan(1000);
    }
  });

  it('classifies additional TLS error codes as non-retryable tls_error and handles invalid resolver output', async () => {
    const job = await makeJob();
    for (const code of ['HOSTNAME_MISMATCH', 'UNABLE_TO_GET_CRL', 'INVALID_CA']) {
      const req = fakeClientRequest();
      const send = vi.fn(() => {
        queueMicrotask(() => req.emit('error', Object.assign(new Error('tls'), { code })));
        return req as unknown as ClientRequest;
      });
      const result = await deliverWith(job, async () => ['8.8.8.8'], send as unknown as typeof httpsRequest);
      expect(result).toEqual({ ok: false, code: 'tls_error', retryable: false });
    }

    const send = vi.fn();
    expect(await deliverWith(job, async () => null as unknown as string[], send as unknown as typeof httpsRequest))
      .toEqual({ ok: false, code: 'dns_failed', retryable: true });
    expect(await deliverWith(job, async () => [123 as unknown as string], send as unknown as typeof httpsRequest))
      .toEqual({ ok: false, code: 'unsafe_address', retryable: false });
    expect(send).not.toHaveBeenCalled();
  });
});

describe('pull-control truncation, depth, chunk, and option hardening', () => {
  const endpoint = 'https://control.example.net/internal/wake-control';

  it('rejects non-string configuration values strictly', () => {
    expect(() => createPullControl({ endpoint: 123 as unknown as string, hub: HUB, token: TOKEN })).toThrow();
    expect(() => createPullControl({ endpoint, hub: null as unknown as string, token: TOKEN })).toThrow();
    expect(() => createPullControl({ endpoint, hub: HUB, token: undefined as unknown as string })).toThrow();
  });

  it('fails immediately on truncated control responses (!res.complete) without waiting for timeout', async () => {
    for (const event of ['close', 'end'] as const) {
      const req = fakeClientRequest();
      const res = fakeResponse({ statusCode: 200, headers: { 'content-type': 'application/json' }, complete: false });
      const send: ControlRequest = (_opts, cb) => {
        queueMicrotask(() => {
          cb(res as unknown as IncomingMessage);
          res.emit('data', Buffer.from('{"ref":null'));
          res.emit(event);
        });
        return req as unknown as ClientRequest;
      };
      const control = createPullControl({ endpoint, hub: HUB, token: TOKEN, request: send });
      const started = performance.now();
      await expect(control.poll(null, new AbortController().signal)).rejects.toMatchObject({ code: 'unavailable' });
      expect(performance.now() - started).toBeLessThan(1000);
    }
  });

  it('rejects deeply nested JSON and tiny-chunk floods in control responses', async () => {
    // Deep nesting
    {
      const req = fakeClientRequest();
      const res = fakeResponse({ statusCode: 200, headers: { 'content-type': 'application/json' }, complete: true });
      const send: ControlRequest = (_opts, cb) => {
        queueMicrotask(() => {
          cb(res as unknown as IncomingMessage);
          res.emit('data', Buffer.from('['.repeat(MAX_JSON_DEPTH + 2) + ']'.repeat(MAX_JSON_DEPTH + 2)));
          res.emit('end');
        });
        return req as unknown as ClientRequest;
      };
      const control = createPullControl({ endpoint, hub: HUB, token: TOKEN, request: send });
      await expect(control.poll(null, new AbortController().signal)).rejects.toMatchObject({ code: 'invalid_response' });
    }

    // Chunk flood
    {
      const req = fakeClientRequest();
      const res = fakeResponse({ statusCode: 200, headers: { 'content-type': 'application/json' }, complete: true });
      const send: ControlRequest = (_opts, cb) => {
        queueMicrotask(() => {
          cb(res as unknown as IncomingMessage);
          for (let i = 0; i < 1030; i++) res.emit('data', Buffer.alloc(0));
        });
        return req as unknown as ClientRequest;
      };
      const control = createPullControl({ endpoint, hub: HUB, token: TOKEN, request: send });
      await expect(control.poll(null, new AbortController().signal)).rejects.toMatchObject({ code: 'invalid_response' });
    }
  });
});

describe('service ingress UTF-8, nesting depth, chunk cap, and disconnect hardening', () => {
  function mockLedger(): AttemptLedger {
    const results = new Map<string, DeliveryResult>();
    return {
      reserve(job: DeliveryJob): Reservation {
        const existing = results.get(job.jobId);
        if (existing) return { kind: 'duplicate', result: existing };
        return { kind: 'reserved' };
      },
      complete(jobId: string, result: DeliveryResult) {
        results.set(jobId, result);
      },
      recordedResult(jobId: string) {
        return results.get(jobId) ?? null;
      },
      close() {},
    } as unknown as AttemptLedger;
  }

  async function startService(maxConcurrent = 16) {
    const deliver = vi.fn(async (): Promise<DeliveryResult> => ({ ok: true, code: 'verified', retryable: false, status: 200 }));
    const server = createWakeService({ token: TOKEN, hub: HUB, ledger: mockLedger(), deliver, maxConcurrent });
    server.listen(0, '127.0.0.1');
    await once(server, 'listening');
    const addr = server.address();
    if (!addr || typeof addr === 'string') throw new Error('missing listener');
    cleanups.push(() => new Promise<void>(resolve => { server.closeAllConnections(); server.close(() => resolve()); }));
    return { origin: `http://127.0.0.1:${addr.port}`, deliver };
  }

  it('rejects non-string token/hub configuration', () => {
    expect(() => createWakeService({ token: 123 as unknown as string, hub: HUB, ledger: mockLedger() })).toThrow();
    expect(() => createWakeService({ token: TOKEN, hub: null as unknown as string, ledger: mockLedger() })).toThrow();
  });

  it('rejects invalid UTF-8 and deeply nested JSON bodies with 400 invalid_json', async () => {
    const { origin, deliver } = await startService();

    // Invalid UTF-8 bytes inside a syntactically valid JSON string
    const badUtf8 = Buffer.concat([Buffer.from('{"a":"'), Buffer.from([0xff, 0xfe]), Buffer.from('"}')]);
    const r1 = await fetch(`${origin}/internal/deliver`, {
      method: 'POST',
      headers: { Authorization: `Bearer ${TOKEN}`, 'Content-Type': 'application/json' },
      body: badUtf8,
    });
    expect(r1.status).toBe(400);
    expect(await r1.json()).toEqual({ error: 'invalid_json' });

    // Deeply nested JSON (> MAX_JSON_DEPTH)
    const deep = '['.repeat(MAX_JSON_DEPTH + 4) + ']'.repeat(MAX_JSON_DEPTH + 4);
    const r2 = await fetch(`${origin}/internal/deliver`, {
      method: 'POST',
      headers: { Authorization: `Bearer ${TOKEN}`, 'Content-Type': 'application/json' },
      body: deep,
    });
    expect(r2.status).toBe(400);
    expect(await r2.json()).toEqual({ error: 'invalid_json' });
    expect(deliver).not.toHaveBeenCalled();
  });

  it('rejects excessive chunked-body fragmentation with 413 body_too_large', async () => {
    const { origin, deliver } = await startService();
    const status = await new Promise<number>(resolve => {
      const req = httpRequest(`${origin}/internal/deliver`, {
        method: 'POST',
        headers: { Authorization: `Bearer ${TOKEN}`, 'Content-Type': 'application/json' },
      }, res => {
        res.resume();
        resolve(res.statusCode ?? 0);
      });
      req.on('error', () => {});
      let sent = 0;
      const push = () => {
        if (req.destroyed || sent >= 1100) {
          if (!req.destroyed) req.end('}');
          return;
        }
        sent++;
        req.write(' ');
        setImmediate(push);
      };
      push();
    });
    expect(status).toBe(413);
    expect(deliver).not.toHaveBeenCalled();
  });

  it('releases active concurrency slot immediately on premature client disconnect', async () => {
    const { origin, deliver } = await startService(1);
    const partial = httpRequest(`${origin}/internal/deliver`, {
      method: 'POST',
      headers: { Authorization: `Bearer ${TOKEN}`, 'Content-Type': 'application/json' },
    });
    partial.on('error', () => {});
    partial.write('{"partial":');
    await new Promise(resolve => setTimeout(resolve, 30));
    partial.destroy();
    await new Promise(resolve => setTimeout(resolve, 50));

    // Must succeed immediately without waiting 2000ms for body_timeout.
    const started = performance.now();
    const ok = await fetch(`${origin}/internal/deliver`, {
      method: 'POST',
      headers: { Authorization: `Bearer ${TOKEN}`, 'Content-Type': 'application/json' },
      body: JSON.stringify(await makeJob()),
    });
    expect(ok.status).toBe(200);
    expect(performance.now() - started).toBeLessThan(1000);
    expect(deliver).toHaveBeenCalledTimes(1);
  });
});

describe('state-files FIFO, bounded UTF-8, and path hardening', () => {
  const savedEnv = {
    OAF_WAKE_STATE_DIR: process.env.OAF_WAKE_STATE_DIR,
    OAF_WAKE_TOKEN_FILE: process.env.OAF_WAKE_TOKEN_FILE,
    OAF_WAKE_HUB: process.env.OAF_WAKE_HUB,
  };
  let savedUmask: number | undefined;

  afterEach(() => {
    for (const [key, val] of Object.entries(savedEnv)) {
      if (val === undefined) delete process.env[key];
      else process.env[key] = val;
    }
    if (savedUmask !== undefined) {
      process.umask(savedUmask);
      savedUmask = undefined;
    }
  });

  function setupStateDir() {
    savedUmask = process.umask();
    const dir = mkdtempSync(join(tmpdir(), 'oaf-wake-state-'));
    chmodSync(dir, 0o700);
    cleanups.push(() => rmSync(dir, { recursive: true, force: true }));
    return dir;
  }

  it('refuses a FIFO (named pipe) token file and state file immediately without hanging', () => {
    const dir = setupStateDir();
    const tokenFifo = join(dir, 'token.fifo');
    execFileSync('mkfifo', ['-m', '0600', tokenFifo]);

    process.env.OAF_WAKE_STATE_DIR = dir;
    process.env.OAF_WAKE_TOKEN_FILE = tokenFifo;
    process.env.OAF_WAKE_HUB = HUB;

    const started = performance.now();
    expect(() => readStateConfig()).toThrow('invalid token file');
    expect(performance.now() - started).toBeLessThan(1000);

    const stateFifo = join(dir, 'attempts.sqlite');
    execFileSync('mkfifo', ['-m', '0600', stateFifo]);
    expect(() => protectedStateFile(dir, 'attempts.sqlite')).toThrow('invalid state file');
  });

  it('rejects invalid UTF-8 token files, oversized token files, and control-character paths', () => {
    const dir = setupStateDir();
    const tokenFile = join(dir, 'token');
    writeFileSync(tokenFile, Buffer.from([0xff, 0xfe, 0x61]), { mode: 0o600 });
    chmodSync(tokenFile, 0o600);

    process.env.OAF_WAKE_STATE_DIR = dir;
    process.env.OAF_WAKE_TOKEN_FILE = tokenFile;
    process.env.OAF_WAKE_HUB = HUB;
    expect(() => readStateConfig()).toThrow();

    writeFileSync(tokenFile, 'a'.repeat(257), { mode: 0o600 });
    chmodSync(tokenFile, 0o600);
    expect(() => readStateConfig()).toThrow('invalid token file');

    process.env.OAF_WAKE_TOKEN_FILE = `${tokenFile}\n`;
    expect(() => readStateConfig()).toThrow('invalid state/token path');

    // Valid owner-only UTF-8 token file still loads cleanly.
    writeFileSync(tokenFile, `${TOKEN}\n`, { mode: 0o600 });
    chmodSync(tokenFile, 0o600);
    process.env.OAF_WAKE_TOKEN_FILE = tokenFile;
    expect(readStateConfig()).toEqual({ stateDir: dir, token: TOKEN, hub: HUB });
  });
});
