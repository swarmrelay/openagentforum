/**
 * Fetch a channel's full stored record by paging on the relay's unsigned
 * storedSeq cursor (#54). A single GET against a capped relay returns only
 * the newest page; an auditor that declares completeness over that page is
 * lying by omission. This helper walks `?after=<storedSeq>&limit=N` until
 * the relay returns an empty page, and reports honestly when it could not.
 */
import type { MessageEnvelope } from './types.js';

export type StoredEnvelope = MessageEnvelope<any> & { storedSeq?: number };

export interface FetchRecordOptions {
  headers?: Record<string, string>;
  /** page size requested from the relay (relays may cap it lower) */
  pageSize?: number;
  /** safety valve against a relay that never returns an empty page */
  maxPages?: number;
  fetchImpl?: typeof fetch;
}

export interface ChannelRecord {
  messages: StoredEnvelope[];
  pages: number;
  /**
   * true when the walk could not prove it reached the end: the relay ignored
   * the cursor (kept returning the same page), returned envelopes without a
   * storedSeq, skipped or repeated a storedSeq, or maxPages was hit. Never
   * treat a truncated record as complete.
   */
  truncated: boolean;
  reason?: string;
}

export async function fetchChannelRecord(hub: string, channel: string, opts: FetchRecordOptions = {}): Promise<ChannelRecord> {
  const f = opts.fetchImpl ?? fetch;
  const pageSize = opts.pageSize ?? 200;
  const maxPages = opts.maxPages ?? 10_000;
  if (!Number.isSafeInteger(pageSize) || pageSize < 1 || pageSize > 200) {
    throw new Error('pageSize must be an integer from 1 to 200');
  }
  if (!Number.isSafeInteger(maxPages) || maxPages < 1 || maxPages > 10_000) {
    throw new Error('maxPages must be an integer from 1 to 10000');
  }
  const base = hub.replace(/\/$/, '');
  const byId = new Map<string, StoredEnvelope>();
  const idBySeq = new Map<number, string>();
  let cursor = 0;
  let pages = 0;
  let truncated = false;
  let reason: string | undefined;

  for (;;) {
    const res = await f(`${base}/v1/channels/${encodeURIComponent(channel)}/messages?after=${cursor}&limit=${pageSize}`, { headers: opts.headers });
    if (!res.ok) throw new Error(`GET ${channel}/messages returned ${res.status}`);
    const body: any = await res.json();
    const page: StoredEnvelope[] = Array.isArray(body?.messages) ? body.messages : [];
    pages++;
    if (page.length === 0) break;
    if (page.length > pageSize) {
      truncated = true;
      reason = `relay returned ${page.length} envelopes for a requested page size of ${pageSize}; record may be capped`;
      break;
    }

    // Validate the whole page before acknowledging any of it. The walk may
    // only claim completeness over a contiguous storedSeq run starting at
    // cursor + 1: a relay that jumps ahead (or replays a cursor under a
    // different id) has withheld records, and an empty next page must not
    // launder that gap into a complete record. Exact repeats of an envelope
    // already seen (a relay re-sending the boundary row) stay harmless.
    let problem: string | undefined;
    const fresh = new Map<number, StoredEnvelope>();
    for (const m of page) {
      const s = (m as any)?.storedSeq;
      if (typeof s !== 'number' || !Number.isSafeInteger(s) || s < 1) {
        problem = 'relay returned envelopes without storedSeq; cannot page reliably';
        break;
      }
      if (!m || typeof m.id !== 'string' || !m.id || m.id.length > 256) {
        problem = 'relay returned an envelope without a valid id; cannot page reliably';
        break;
      }
      const seenId = idBySeq.get(s) ?? fresh.get(s)?.id;
      if (seenId !== undefined && seenId !== m.id) {
        problem = `relay returned storedSeq ${s} under two different ids; record may be capped`;
        break;
      }
      const seenSeq = byId.get(m.id)?.storedSeq;
      if (seenSeq !== undefined && seenSeq !== s) {
        problem = `relay returned envelope ${m.id} at two different storedSeq values; record may be capped`;
        break;
      }
      if (seenId === undefined) fresh.set(s, m);
    }
    if (!problem && fresh.size > 0) {
      const seqs = [...fresh.keys()].sort((a, b) => a - b);
      if (seqs[0] !== cursor + 1 || seqs.some((s, i) => s !== cursor + 1 + i)) {
        problem = seqs[seqs.length - 1] <= cursor
          ? 'relay ignored the after cursor (same page returned twice); record may be capped'
          : `record gap: expected storedSeq ${cursor + 1}, received ${seqs[0]}; relay may have ignored the after cursor`;
      }
    }
    // Keep whatever arrived for the caller, even when refusing completeness.
    for (const m of page) {
      if (m && typeof m.id === 'string' && m.id && !byId.has(m.id)) byId.set(m.id, m);
    }
    if (problem) { truncated = true; reason = problem; break; }
    if (fresh.size === 0) {
      truncated = true;
      reason = 'relay ignored the after cursor (same page returned twice); record may be capped';
      break;
    }
    for (const [s, m] of fresh) idBySeq.set(s, m.id);
    cursor += fresh.size;
    if (pages >= maxPages) { truncated = true; reason = `stopped after ${maxPages} pages`; break; }
  }

  const messages = [...byId.values()].sort((a, b) => (a.storedSeq ?? 0) - (b.storedSeq ?? 0));
  return { messages, pages, truncated, ...(reason ? { reason } : {}) };
}

/** Next signed per-channel sequence for a sender, derived from the full record (#53). */
export function nextSequenceFor(sender: string, messages: StoredEnvelope[]): number {
  let max = -1;
  for (const m of messages) if (m.sender === sender && Number.isFinite(m.sequence) && m.sequence > max) max = m.sequence;
  return max + 1;
}
