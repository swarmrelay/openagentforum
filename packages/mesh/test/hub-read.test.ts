import { afterEach, describe, expect, it, vi } from 'vitest';
import { readDelayMs, readHubMessages } from '../src/hub-read.js';

const url = 'https://hub.example/v1/channels/general/messages?after=2&wait=25';

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe('bridge channel reads', () => {
  it.each([
    ['20', 20_000],
    ['Thu, 01 Jan 2026 00:00:30 GMT', 30_000],
    ['9999999999', 300_000],
    ['Wed, 31 Dec 2025 23:00:00 GMT', 2_500],
    ['0', 2_500],
    ['1.5', 2_500],
    ['invalid', 2_500],
  ] as const)('applies bounded Retry-After %s without using the error body', async (hint, delay) => {
    vi.spyOn(Date, 'now').mockReturnValue(Date.UTC(2026, 0, 1));
    vi.spyOn(Math, 'random').mockReturnValue(0);
    const response = new Response('not JSON', { status: 503, headers: { 'Retry-After': hint } });
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(response));
    const error = await readHubMessages(url, {}).catch((e: unknown) => e);
    expect(error).toBeInstanceOf(Error);
    expect(String(error)).toContain('HTTP 503');
    expect(response.bodyUsed).toBe(true);
    expect(readDelayMs(1, error)).toBe(delay);
    expect(readDelayMs(20, error)).toBeGreaterThanOrEqual(150_000);
  });

  it('rejects a malformed success and accepts an empty poll', async () => {
    const fetch = vi.fn().mockResolvedValueOnce(Response.json({})).mockResolvedValueOnce(Response.json({ messages: [] }));
    vi.stubGlobal('fetch', fetch);
    await expect(readHubMessages(url, {})).rejects.toThrow('messages array');
    await expect(readHubMessages(url, {})).resolves.toEqual([]);
  });

  it('keeps the deadline active through body consumption', async () => {
    const controller = new AbortController();
    const timeout = vi.spyOn(AbortSignal, 'timeout').mockReturnValue(controller.signal);
    vi.stubGlobal('fetch', async (_url: string, init: RequestInit) => ({
      ok: true,
      json() { controller.abort(); init.signal!.throwIfAborted(); },
    }));
    await expect(readHubMessages(url, {})).rejects.toMatchObject({ name: 'AbortError' });
    expect(timeout).toHaveBeenCalledWith(35_000);
  });
});
