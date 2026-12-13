/** All limits are per request, not an aggregate abuse/rate-limit policy. */
export const REQUEST_BYTES = 16 * 1024;
export const PAGE_BYTES = 256 * 1024;
export const RESULT_BYTES = 2 * 1024 * 1024;
export const REQUEST_READ_MS = 2_000;
export const PUBLIC_READ_MS = 5_000;
export const MAX_JSON_DEPTH = 32;

export class BoundedReadError extends Error {
  constructor(readonly kind: 'limit' | 'timeout' | 'invalid') {
    super(kind);
  }
}

export function exceedsJsonDepth(raw: string, maxDepth = MAX_JSON_DEPTH): boolean {
  if (!Number.isSafeInteger(maxDepth) || maxDepth < 0) return true;
  let depth = 0;
  let inString = false;
  let escaped = false;
  for (let i = 0; i < raw.length; i++) {
    const ch = raw.charCodeAt(i);
    if (inString) {
      if (escaped) {
        escaped = false;
      } else if (ch === 0x5c) {
        escaped = true;
      } else if (ch === 0x22) {
        inString = false;
      }
      continue;
    }
    if (ch === 0x22) {
      inString = true;
    } else if (ch === 0x7b || ch === 0x5b) {
      if (++depth > maxDepth) return true;
    } else if (ch === 0x7d || ch === 0x5d) {
      if (depth > 0) depth--;
    }
  }
  return false;
}

export function deadline(ms: number, parent?: AbortSignal) {
  const controller = new AbortController();
  let timer: ReturnType<typeof setTimeout> | undefined;
  const abort = () => {
    if (timer !== undefined) {
      clearTimeout(timer);
      timer = undefined;
    }
    parent?.removeEventListener('abort', abort);
    if (!controller.signal.aborted) controller.abort();
  };
  if (parent?.aborted || !Number.isFinite(ms) || ms <= 0) {
    controller.abort();
  } else {
    timer = setTimeout(abort, ms);
    parent?.addEventListener('abort', abort, { once: true });
  }
  return {
    signal: controller.signal,
    close() {
      abort();
    },
  };
}

export async function withSignal<T>(promise: Promise<T>, signal: AbortSignal): Promise<T> {
  // Always observe late rejections so an operation failing after timeout/abort
  // cannot surface as an unhandled promise rejection.
  const observed = Promise.resolve(promise);
  observed.catch(() => {});
  if (signal.aborted) throw new BoundedReadError('timeout');
  let abort = () => {};
  try {
    return await Promise.race([
      observed,
      new Promise<never>((_, reject) => {
        abort = () => reject(new BoundedReadError('timeout'));
        signal.addEventListener('abort', abort, { once: true });
        if (signal.aborted) abort();
      }),
    ]);
  } finally {
    signal.removeEventListener('abort', abort);
  }
}

// Cancellation must not wait on a stalled/misbehaving underlying source.
export function cancelBody(body: ReadableStream<Uint8Array> | null) {
  if (body && !body.locked) void body.cancel().catch(() => {});
}

export async function readBounded(
  body: ReadableStream<Uint8Array> | null, maxBytes: number, signal: AbortSignal,
): Promise<string> {
  if (!Number.isSafeInteger(maxBytes) || maxBytes < 0) throw new BoundedReadError('limit');
  if (signal.aborted) throw new BoundedReadError('timeout');
  if (!body) return '';
  const reader = body.getReader();
  const chunks: Uint8Array[] = [];
  let size = 0, reads = 0, complete = false;
  try {
    for (;;) {
      if (signal.aborted) throw new BoundedReadError('timeout');
      // Also bounds empty/tiny-chunk work, independently of byte size and timers.
      if (++reads > 4096) throw new BoundedReadError('limit');
      const { value, done } = await withSignal(reader.read(), signal);
      if (done) { complete = true; break; }
      if (!(value instanceof Uint8Array)) throw new BoundedReadError('invalid');
      size += value.byteLength;
      if (size > maxBytes) throw new BoundedReadError('limit');
      chunks.push(value.slice());
    }
    const bytes = new Uint8Array(size);
    let offset = 0;
    for (const chunk of chunks) { bytes.set(chunk, offset); offset += chunk.byteLength; }
    try { return new TextDecoder('utf-8', { fatal: true, ignoreBOM: false }).decode(bytes); }
    catch { throw new BoundedReadError('invalid'); }
  } finally {
    if (!complete) void reader.cancel().catch(() => {});
    reader.releaseLock();
  }
}
