import { afterEach, describe, expect, it, vi } from 'vitest';
import { createPublicMcpHandler } from '../src/index.js';
import {
  BoundedReadError, cancelBody, deadline, exceedsJsonDepth,
  MAX_JSON_DEPTH, PAGE_BYTES, readBounded, REQUEST_BYTES, withSignal,
} from '../src/bounds.js';

const endpoint = 'https://connector.example';
const rpc = (method = 'tools/list', params?: object) => ({
  jsonrpc: '2.0', id: 1, method, ...(params ? { params } : {}),
});
const decode = async (response: Response) => {
  const text = await response.text();
  return JSON.parse(text.startsWith('event:') ? text.split('\n').find(line => line.startsWith('data:'))!.slice(5) : text);
};

function trackedBody(text = JSON.stringify(rpc())) {
  let cancelled = false;
  let reads = 0;
  const encoded = new TextEncoder().encode(text);
  const stream = new ReadableStream<Uint8Array>({
    pull(controller) {
      if (reads++ === 0) controller.enqueue(encoded);
      else controller.close();
    },
    cancel() {
      cancelled = true;
    },
  }, { highWaterMark: 0 });
  return { stream, get cancelled() { return cancelled; }, get reads() { return reads; } };
}

afterEach(() => {
  vi.useRealTimers();
  vi.restoreAllMocks();
});

describe('bounds hardening', () => {
  it('enforces pre-parse JSON nesting depth while ignoring brackets inside strings', () => {
    expect(exceedsJsonDepth('['.repeat(MAX_JSON_DEPTH) + ']'.repeat(MAX_JSON_DEPTH))).toBe(false);
    expect(exceedsJsonDepth('['.repeat(MAX_JSON_DEPTH + 1) + ']'.repeat(MAX_JSON_DEPTH + 1))).toBe(true);
    // Brackets inside quoted strings and escaped quotes/backslashes do not affect depth.
    expect(exceedsJsonDepth(JSON.stringify({ text: '['.repeat(100) + '\\"\\\\' + '{'.repeat(100) }))).toBe(false);
    // Unmatched closing brackets cannot drive depth negative to hide subsequent nesting.
    expect(exceedsJsonDepth('}'.repeat(20) + '{'.repeat(MAX_JSON_DEPTH + 1))).toBe(true);
    // Invalid maxDepth fails closed.
    expect(exceedsJsonDepth('{}', Number.NaN)).toBe(true);
    expect(exceedsJsonDepth('{}', -1)).toBe(true);
  });

  it('rejects invalid maxBytes and non-Uint8Array chunks instead of bypassing byte limits', async () => {
    const signal = new AbortController().signal;
    for (const badLimit of [Number.NaN, -1, Number.POSITIVE_INFINITY, 1.5]) {
      const { stream, reads } = trackedBody('ok');
      await expect(readBounded(stream, badLimit, signal)).rejects.toMatchObject({ kind: 'limit' });
      expect(reads).toBe(0);
    }

    let cancelled = false;
    const hostile = new ReadableStream<unknown>({
      start(controller) {
        controller.enqueue('not-a-uint8array');
      },
      cancel() { cancelled = true; },
    }) as unknown as ReadableStream<Uint8Array>;
    await expect(readBounded(hostile, 1024, signal)).rejects.toBeInstanceOf(BoundedReadError);
    expect(cancelled).toBe(true);
    expect(hostile.locked).toBe(false);
  });

  it('defensively copies stream chunks so reused buffers cannot mutate buffered data', async () => {
    const shared = new Uint8Array([0x61, 0x62, 0x63]); // "abc"
    let step = 0;
    const stream = new ReadableStream<Uint8Array>({
      pull(controller) {
        if (step === 0) {
          step++;
          controller.enqueue(shared);
        } else if (step === 1) {
          step++;
          shared.set([0x78, 0x79, 0x7a]); // mutate in place to "xyz" after chunk 0 was delivered
          controller.enqueue(shared);
        } else {
          controller.close();
        }
      },
    }, { highWaterMark: 0 });
    const text = await readBounded(stream, 64, new AbortController().signal);
    expect(text).toBe('abcxyz');
  });

  it('observes late rejections in withSignal without emitting unhandledRejection', async () => {
    const unhandled: unknown[] = [];
    const onUnhandled = (reason: unknown) => { unhandled.push(reason); };
    process.on('unhandledRejection', onUnhandled);
    try {
      // Case 1: signal aborts before promise rejects later
      const c1 = new AbortController();
      let rejectLater!: (err: Error) => void;
      const p1 = new Promise<string>((_, reject) => { rejectLater = reject; });
      const race1 = withSignal(p1, c1.signal);
      c1.abort();
      await expect(race1).rejects.toMatchObject({ kind: 'timeout' });
      rejectLater(new Error('late failure after timeout'));

      // Case 2: signal is already aborted before withSignal is invoked
      const c2 = new AbortController();
      c2.abort();
      const p2 = Promise.reject(new Error('already failing'));
      await expect(withSignal(p2, c2.signal)).rejects.toMatchObject({ kind: 'timeout' });

      await new Promise(resolve => setTimeout(resolve, 20));
      expect(unhandled).toEqual([]);
    } finally {
      process.off('unhandledRejection', onUnhandled);
    }
  });

  it('cleans up deadline timers immediately on pre-abort, invalid ms, or parent abort', () => {
    vi.useFakeTimers();
    const alreadyAborted = new AbortController();
    alreadyAborted.abort();
    const d1 = deadline(5_000, alreadyAborted.signal);
    expect(d1.signal.aborted).toBe(true);
    expect(vi.getTimerCount()).toBe(0);

    const d2 = deadline(Number.NaN);
    expect(d2.signal.aborted).toBe(true);
    expect(vi.getTimerCount()).toBe(0);

    const parent = new AbortController();
    const d3 = deadline(5_000, parent.signal);
    expect(vi.getTimerCount()).toBe(1);
    parent.abort();
    expect(d3.signal.aborted).toBe(true);
    expect(vi.getTimerCount()).toBe(0);
    d3.close();
  });

  it('skips locked streams safely in cancelBody', () => {
    const stream = new ReadableStream<Uint8Array>({});
    const reader = stream.getReader();
    expect(() => cancelBody(stream)).not.toThrow();
    reader.releaseLock();
    cancelBody(stream);
  });
});

describe('handler early-rejection cleanup, JSON-RPC/depth guards, and header isolation', () => {
  const makeHandler = (
    readPublic = vi.fn(async () => new Response('# Public', { headers: { 'content-type': 'text/markdown; charset=utf-8' } })),
    admitRequest?: (signal: AbortSignal) => Promise<{ allowed: boolean; retryAfterSeconds: number }>,
  ) => ({
    readPublic,
    handle: createPublicMcpHandler({
      endpointOrigin: endpoint,
      browserOrigins: ['https://client.example'],
      readPublic,
      admitRequest,
    }),
  });

  it('validates configuration types strictly', () => {
    expect(() => createPublicMcpHandler({ endpointOrigin: 123 as unknown as string, readPublic: async () => new Response() })).toThrow();
    expect(() => createPublicMcpHandler({ endpointOrigin: endpoint, readPublic: null as unknown as never })).toThrow();
  });

  it('cancels unconsumed request bodies on all early rejections (403, 404, 405, 413, 415, 204)', async () => {
    const { handle, readPublic } = makeHandler();
    const cases: Array<{ label: string; make: (body: ReadableStream<Uint8Array>) => Request; status: number }> = [
      {
        label: '403 invalid host',
        make: body => new Request(endpoint + '/mcp', { method: 'POST', headers: { host: 'evil.example', 'content-type': 'application/json' }, body, duplex: 'half' } as RequestInit),
        status: 403,
      },
      {
        label: '403 invalid origin',
        make: body => new Request(endpoint + '/mcp', { method: 'POST', headers: { origin: 'https://evil.example', 'content-type': 'application/json' }, body, duplex: 'half' } as RequestInit),
        status: 403,
      },
      {
        label: '404 wrong path',
        make: body => new Request(endpoint + '/other', { method: 'POST', headers: { 'content-type': 'application/json' }, body, duplex: 'half' } as RequestInit),
        status: 404,
      },
      {
        label: '204 OPTIONS',
        make: body => new Request(endpoint + '/mcp', { method: 'OPTIONS', headers: { origin: 'https://client.example' }, body, duplex: 'half' } as RequestInit),
        status: 204,
      },
      {
        label: '405 PUT',
        make: body => new Request(endpoint + '/mcp', { method: 'PUT', headers: { 'content-type': 'application/json' }, body, duplex: 'half' } as RequestInit),
        status: 405,
      },
      {
        label: '415 non-JSON content-type',
        make: body => new Request(endpoint + '/mcp', { method: 'POST', headers: { 'content-type': 'text/plain' }, body, duplex: 'half' } as RequestInit),
        status: 415,
      },
      {
        label: '415 content-encoding',
        make: body => new Request(endpoint + '/mcp', { method: 'POST', headers: { 'content-type': 'application/json', 'content-encoding': 'gzip' }, body, duplex: 'half' } as RequestInit),
        status: 415,
      },
      {
        label: '413 declared content-length',
        make: body => new Request(endpoint + '/mcp', { method: 'POST', headers: { 'content-type': 'application/json', 'content-length': String(REQUEST_BYTES + 1) }, body, duplex: 'half' } as RequestInit),
        status: 413,
      },
    ];

    for (const c of cases) {
      const body = trackedBody();
      const response = await handle(c.make(body.stream));
      expect(response.status, c.label).toBe(c.status);
      expect(body.cancelled, `${c.label} should cancel body`).toBe(true);
    }
    expect(readPublic).not.toHaveBeenCalled();
  });

  it('rejects pre-aborted requests with 408 without invoking host admission or reading the body', async () => {
    const admitRequest = vi.fn(async () => ({ allowed: true, retryAfterSeconds: 1 }));
    const { handle, readPublic } = makeHandler(undefined, admitRequest);
    const controller = new AbortController();
    controller.abort();
    const body = trackedBody();
    const req = new Request(endpoint + '/mcp', {
      method: 'POST',
      headers: { 'content-type': 'application/json' },
      body: body.stream,
      signal: controller.signal,
      duplex: 'half',
    } as RequestInit);
    const response = await handle(req);
    expect(response.status).toBe(408);
    expect(body.cancelled).toBe(true);
    expect(admitRequest).not.toHaveBeenCalled();
    expect(readPublic).not.toHaveBeenCalled();
  });

  it('rejects deeply nested JSON bodies before JSON.parse / SDK instantiation', async () => {
    const { handle, readPublic } = makeHandler();
    const deep = '{"jsonrpc":"2.0","id":1,"method":"ping","params":' + '['.repeat(MAX_JSON_DEPTH + 1) + ']'.repeat(MAX_JSON_DEPTH + 1) + '}';
    const req = new Request(endpoint + '/mcp', {
      method: 'POST',
      headers: { 'content-type': 'application/json', accept: 'application/json, text/event-stream' },
      body: deep,
    });
    const response = await handle(req);
    expect(response.status).toBe(400);
    const body = await response.json();
    expect(body.error.code).toBe(-32700);
    expect(readPublic).not.toHaveBeenCalled();
  });

  it('rejects non-JSON-RPC-2.0 envelopes before SDK instantiation', async () => {
    const { handle, readPublic } = makeHandler();
    for (const payload of [
      { method: 'tools/list' },
      { jsonrpc: '1.0', id: 1, method: 'tools/list' },
      { jsonrpc: 2, id: 1, method: 'tools/list' },
    ]) {
      const req = new Request(endpoint + '/mcp', {
        method: 'POST',
        headers: { 'content-type': 'application/json', accept: 'application/json, text/event-stream' },
        body: JSON.stringify(payload),
      });
      const response = await handle(req);
      expect(response.status).toBe(400);
    }
    expect(readPublic).not.toHaveBeenCalled();
  });

  it('strips non-allowlisted headers (Authorization, Cookie, MCP-Session-Id, Last-Event-ID) before SDK dispatch', async () => {
    const { handle } = makeHandler();
    const req = new Request(endpoint + '/mcp', {
      method: 'POST',
      headers: {
        'content-type': 'application/json',
        accept: 'application/json, text/event-stream',
        authorization: 'Bearer secret-token',
        cookie: 'session=secret',
        'mcp-session-id': 'forged-session-id',
        'last-event-id': '999',
        'x-forwarded-host': 'evil.example',
      },
      body: JSON.stringify(rpc('tools/call', { name: 'list_channels', arguments: {} })),
    });
    const response = await handle(req);
    expect(response.status).toBe(200);
    expect(response.headers.has('mcp-session-id')).toBe(false);
    const decoded = await decode(response);
    expect(decoded.result.isError).not.toBe(true);
    expect(decoded.result.content[0].text).toContain('# Public');
  });

  it('handles malformed request.url safely without throwing', async () => {
    const { handle } = makeHandler();
    const body = trackedBody();
    const synthetic = {
      url: 'not a valid url',
      method: 'POST',
      headers: new Headers(),
      body: body.stream,
      signal: new AbortController().signal,
    } as unknown as Request;
    const response = await handle(synthetic);
    expect(response.status).toBe(400);
    expect(body.cancelled).toBe(true);
  });
});

describe('public reader upstream response hardening', () => {
  it('rejects non-identity Content-Encoding and oversized/invalid declared Content-Length before reading body', async () => {
    for (const headers of [
      { 'content-type': 'text/markdown; charset=utf-8', 'content-encoding': 'gzip' },
      { 'content-type': 'text/markdown; charset=utf-8', 'content-encoding': 'br' },
      { 'content-type': 'text/markdown; charset=utf-8', 'content-length': String(PAGE_BYTES + 1) },
      { 'content-type': 'text/markdown; charset=utf-8', 'content-length': 'not-a-number' },
    ]) {
      const upstreamBody = trackedBody('# Should not be read');
      const readPublic = vi.fn(async () => new Response(upstreamBody.stream, { status: 200, headers }));
      const handle = createPublicMcpHandler({ endpointOrigin: endpoint, readPublic });
      const req = new Request(endpoint + '/mcp', {
        method: 'POST',
        headers: { 'content-type': 'application/json', accept: 'application/json, text/event-stream' },
        body: JSON.stringify(rpc('tools/call', { name: 'list_channels', arguments: {} })),
      });
      const response = await handle(req);
      const decoded = await decode(response);
      expect(decoded.result.isError).toBe(true);
      expect(upstreamBody.cancelled).toBe(true);
      expect(upstreamBody.reads).toBe(0);
    }

    // Explicit identity Content-Encoding remains accepted.
    const readPublic = vi.fn(async () => new Response('# Identity OK', {
      status: 200,
      headers: { 'content-type': 'text/markdown; charset=utf-8', 'content-encoding': 'identity', 'content-length': '13' },
    }));
    const handle = createPublicMcpHandler({ endpointOrigin: endpoint, readPublic });
    const req = new Request(endpoint + '/mcp', {
      method: 'POST',
      headers: { 'content-type': 'application/json', accept: 'application/json, text/event-stream' },
      body: JSON.stringify(rpc('tools/call', { name: 'list_channels', arguments: {} })),
    });
    const decoded = await decode(await handle(req));
    expect(decoded.result.isError).not.toBe(true);
    expect(decoded.result.content[0].text).toContain('# Identity OK');
  });
});
