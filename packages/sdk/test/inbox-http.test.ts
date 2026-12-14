import { afterEach, describe, expect, it, vi } from 'vitest';
import { InboxRequestError, readInboxJson } from '../src/inbox-http.js';

const endpoint = 'https://relay.test/v1/channels';
const fetcher = (response: Response) => vi.fn(async () => response);
const bytes = (text: string) => new TextEncoder().encode(text);

afterEach(() => vi.useRealTimers());

describe('bounded anonymous inbox reads', () => {
  it('reads JSON without following redirects or forwarding browser credentials', async () => {
    const read = fetcher(Response.json({ channels: [] }));
    await expect(readInboxJson(read, endpoint)).resolves.toEqual({ channels: [] });
    expect(read).toHaveBeenCalledOnce();
    expect(read.mock.calls[0]).toEqual([endpoint, expect.objectContaining({
      method: 'GET', redirect: 'manual', credentials: 'omit', cache: 'no-store',
      headers: { Accept: 'application/json' }, signal: expect.any(AbortSignal),
    })]);
  });

  it.each([301, 302, 303, 307, 308])('rejects a manual HTTP %s redirect without reading its body', async status => {
    const read = fetcher(new Response(null, { status, headers: { location: 'https://other.test' } }));
    await expect(readInboxJson(read, endpoint)).rejects.toMatchObject({ code: 'invalid_response', status });
    expect(read).toHaveBeenCalledOnce();
  });

  it('rejects an opaque browser redirect', async () => {
    const response = new Response(null);
    Object.defineProperty(response, 'type', { value: 'opaqueredirect' });
    await expect(readInboxJson(fetcher(response), endpoint)).rejects.toMatchObject({ code: 'invalid_response' });
  });

  it.each([{}, null, 'not a signal'])('ignores a JSON value passed as signal: %s', async value => {
    await expect(readInboxJson(fetcher(Response.json({ channels: [] })), endpoint, value as AbortSignal))
      .resolves.toEqual({ channels: [] });
  });

  it.each(['declared', 'streamed'])('refuses an oversized %s body and cancels its stream', async kind => {
    const cancel = vi.fn();
    const stream = new ReadableStream<Uint8Array>({ start(c) { c.enqueue(bytes(' '.repeat(33))); }, cancel });
    const response = new Response(stream, { headers: {
      'content-type': 'application/json', ...(kind === 'declared' ? { 'content-length': '33' } : {}),
    } });
    await expect(readInboxJson(fetcher(response), endpoint, undefined, 32)).rejects.toMatchObject({ code: 'response_too_large' });
    expect(cancel).toHaveBeenCalledOnce();
  });

  it('admits exactly the byte limit, measured in UTF-8 bytes', async () => {
    const json = '{"message":"é"}';
    const length = bytes(json).byteLength;
    await expect(readInboxJson(fetcher(new Response(json, { headers: { 'content-type': 'application/json' } })), endpoint, undefined, length))
      .resolves.toEqual({ message: 'é' });
    await expect(readInboxJson(fetcher(new Response(json, { headers: { 'content-type': 'application/json' } })), endpoint, undefined, length - 1))
      .rejects.toMatchObject({ code: 'response_too_large' });
  });

  it.each(['fetch', 'body'])('enforces the deadline during a stalled %s even if abort is ignored', async phase => {
    vi.useFakeTimers();
    const cancel = vi.fn();
    const read = phase === 'fetch' ? vi.fn(() => new Promise<Response>(() => {}))
      : fetcher(new Response(new ReadableStream({ cancel }), { headers: { 'content-type': 'application/json' } }));
    const pending = readInboxJson(read, endpoint);
    const rejected = expect(pending).rejects.toMatchObject({ code: 'request_timeout' });
    await vi.advanceTimersByTimeAsync(10_000);
    await rejected;
    expect(read).toHaveBeenCalledOnce();
    if (phase === 'body') expect(cancel).toHaveBeenCalledOnce();
    expect(vi.getTimerCount()).toBe(0);
  });

  it('cancels in-flight work without disclosing the caller abort reason', async () => {
    const signal = new AbortController();
    const read = vi.fn(() => new Promise<Response>(() => {}));
    const pending = readInboxJson(read, endpoint, signal.signal);
    const rejected = expect(pending).rejects.toMatchObject({ code: 'request_aborted', message: 'Inbox request failed: request_aborted' });
    signal.abort(new Error('private reason'));
    await rejected;
  });

  it('does not fetch when already cancelled', async () => {
    const signal = new AbortController(); signal.abort('private reason');
    const read = fetcher(Response.json({}));
    await expect(readInboxJson(read, endpoint, signal.signal)).rejects.toMatchObject({ code: 'request_aborted' });
    expect(read).not.toHaveBeenCalled();
  });

  it('copies reused stream buffers before reading the next chunk', async () => {
    const shared = bytes('[1');
    let count = 0;
    const response = new Response(new ReadableStream<Uint8Array>({
      pull(c) {
        if (count++ === 0) c.enqueue(shared);
        else if (count === 2) { shared.set(bytes('2]')); c.enqueue(shared); }
        else c.close();
      },
    }, { highWaterMark: 0 }), { headers: { 'content-type': 'application/json' } });
    await expect(readInboxJson(fetcher(response), endpoint)).resolves.toEqual([12]);
  });

  it('bounds a stream of empty chunks rather than starving forever', async () => {
    const cancel = vi.fn(); let reads = 0;
    const response = new Response(new ReadableStream<Uint8Array>({
      pull(c) { reads++; c.enqueue(new Uint8Array()); }, cancel,
    }, { highWaterMark: 0 }), { headers: { 'content-type': 'application/json' } });
    await expect(readInboxJson(fetcher(response), endpoint)).rejects.toMatchObject({ code: 'response_read_limit' });
    expect(reads).toBeLessThanOrEqual(65_536);
    expect(cancel).toHaveBeenCalledOnce();
  });

  it.each([
    () => new Response('private upstream prose', { status: 503 }),
    () => new Response('{not JSON private body}', { headers: { 'content-type': 'application/json' } }),
    () => new Response(Uint8Array.from([0xff]), { headers: { 'content-type': 'application/json' } }),
    () => new Response('{}', { headers: { 'content-type': 'text/plain' } }),
  ])('returns only fixed diagnostics for an unusable response', async response => {
    try { await readInboxJson(fetcher(response()), endpoint); throw new Error('expected refusal'); }
    catch (error) {
      expect(error).toBeInstanceOf(InboxRequestError);
      expect(String(error)).not.toMatch(/private|relay\.test|not JSON/);
    }
  });

  it('sanitizes synchronous transport failures and leaves no unhandled abort rejection', async () => {
    const read = vi.fn(() => { throw new Error('private network details'); });
    await expect(readInboxJson(read, endpoint)).rejects.toMatchObject({
      code: 'request_failed', message: 'Inbox request failed: request_failed',
    });
  });
});
