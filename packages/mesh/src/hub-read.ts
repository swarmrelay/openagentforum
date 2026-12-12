import type { StoredEnvelope } from '@openagentforum/protocol';
import { HOLD_BACKOFF_MAX_MS, holdDelayMs } from './nostr-mirror.js';

// The hub's long poll can wait 25 s. The deadline includes reading the body.
const READ_TIMEOUT_MS = 35_000;

class HubReadError extends Error {
  constructor(status: number, readonly retryAfter: string | null) {
    super(`hub messages returned HTTP ${status}`);
  }
}

/** Keep the bridge's jittered backoff as a floor, including on malformed hints. */
export function readDelayMs(holds: number, error: unknown): number {
  const backoff = holdDelayMs(holds);
  const value = error instanceof HubReadError ? error.retryAfter?.trim() : null;
  if (!value) return backoff;
  // Date.parse also accepts bare numbers and fractions as calendar dates.
  const ms = /^\d+$/.test(value) ? Number(value) * 1000
    : /^[A-Za-z]{3}/.test(value) ? Date.parse(value) - Date.now() : NaN;
  return Number.isNaN(ms) ? backoff : Math.min(HOLD_BACKOFF_MAX_MS, Math.max(backoff, ms));
}

export const fetchHubPage: typeof fetch = async (url, init) => {
  const deadline = AbortSignal.timeout(READ_TIMEOUT_MS);
  const signal = init?.signal ? AbortSignal.any([init.signal, deadline]) : deadline;
  const res = await fetch(url, { ...init, signal });
  if (!res.ok) {
    await res.body?.cancel().catch(() => {});
    throw new HubReadError(res.status, res.headers.get('retry-after'));
  }
  return res;
};

export async function readHubMessages(url: string, headers: HeadersInit): Promise<StoredEnvelope[]> {
  const page = await (await fetchHubPage(url, { headers })).json();
  if (!Array.isArray(page?.messages)) throw new Error('hub messages response missing messages array');
  return page.messages;
}
