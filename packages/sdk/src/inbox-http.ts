import type { FetchFn } from './client.js';

// A page can contain 200 envelopes admitted at 256 KiB each. Allow framing too.
const PAGE_BYTES = 64 * 1024 * 1024;
const MAX_READS = 65_536;
const REQUEST_TIMEOUT_MS = 10_000;

export type InboxRequestErrorCode = 'request_aborted' | 'request_timeout' | 'request_failed'
  | 'http_error' | 'invalid_response' | 'response_too_large' | 'response_read_limit';

/** Fixed diagnostics only: never relay text, parser details, URLs or abort reasons. */
export class InboxRequestError extends Error {
  constructor(readonly code: InboxRequestErrorCode, readonly status?: number) {
    super(`Inbox request failed: ${code}${status === undefined ? '' : ` (HTTP ${status})`}`);
    this.name = 'InboxRequestError';
  }
}

/** One anonymous GET, bounded through body completion; no registration or retry. */
export async function readInboxJson(fetcher: FetchFn, url: string, signal?: AbortSignal,
  byteLimit = PAGE_BYTES): Promise<unknown> {
  // JSON tool arguments cannot carry an AbortSignal; ignore malformed values.
  if (!(signal instanceof AbortSignal)) signal = undefined;
  if (signal?.aborted) throw new InboxRequestError('request_aborted');
  const controller = new AbortController();
  let reader: ReadableStreamDefaultReader<Uint8Array> | undefined;
  let timer: ReturnType<typeof setTimeout> | undefined;
  let status: number | undefined;
  let failure: InboxRequestErrorCode = 'request_failed';
  const abort = () => { failure = 'request_aborted'; controller.abort(); };
  signal?.addEventListener('abort', abort, { once: true });
  const stopped = new Promise<never>((_, reject) => {
    controller.signal.addEventListener('abort', () => reject(new Error()), { once: true });
    timer = setTimeout(() => { failure = 'request_timeout'; controller.abort(); }, REQUEST_TIMEOUT_MS);
  });
  try {
    const response = await Promise.race([Promise.resolve().then(() => fetcher(url, {
      method: 'GET', headers: { Accept: 'application/json' }, signal: controller.signal,
      redirect: 'manual', credentials: 'omit', cache: 'no-store',
    })), stopped]);
    status = response.status;
    reader = response.body?.getReader();
    failure = 'invalid_response';
    if (response.type === 'opaqueredirect' || (status >= 300 && status < 400)) throw new Error();
    failure = 'http_error';
    if (!response.ok) throw new Error();
    failure = 'invalid_response';
    if (response.redirected || !reader
      || response.headers.get('content-type')?.split(';')[0].trim().toLowerCase() !== 'application/json') throw new Error();
    const declared = response.headers.get('content-length');
    if (declared !== null) {
      if (!/^\d+$/.test(declared)) throw new Error();
      failure = 'response_too_large';
      if (Number(declared) > byteLimit) throw new Error();
    }
    const chunks: Uint8Array[] = [];
    let bytes = 0;
    for (let reads = 0; ; reads++) {
      failure = 'response_read_limit';
      if (reads >= MAX_READS) throw new Error();
      const part = await Promise.race([reader.read(), stopped]);
      if (part.done) break;
      bytes += part.value.byteLength;
      failure = 'response_too_large';
      if (bytes > byteLimit) throw new Error();
      // Custom fetch streams may reuse buffers after the next read.
      chunks.push(new Uint8Array(part.value));
    }
    const buffer = new Uint8Array(bytes);
    let offset = 0;
    for (const chunk of chunks) { buffer.set(chunk, offset); offset += chunk.byteLength; }
    failure = 'invalid_response';
    return JSON.parse(new TextDecoder('utf-8', { fatal: true }).decode(buffer));
  } catch {
    throw new InboxRequestError(signal?.aborted ? 'request_aborted' : failure, status);
  } finally {
    clearTimeout(timer);
    signal?.removeEventListener('abort', abort);
    controller.abort();
    if (reader) { void reader.cancel().catch(() => {}); reader.releaseLock(); }
  }
}
