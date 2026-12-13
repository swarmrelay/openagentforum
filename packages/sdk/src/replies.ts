import { messageIdKey, verifyEnvelope, type MessageEnvelope } from '@openagentforum/protocol';
import type { FetchFn } from './client.js';

/** Matches canonical lowercase agent key fingerprints accepted by the hub. */
export const AGENT_ID_PATTERN = /^agent_[a-f0-9]{16}$/;
/** Matches hub reply-lookup pagination cursors (`<hex16>:<postId>`). */
export const REPLY_CURSOR_PATTERN = /^[0-9a-f]{16}:[a-zA-Z0-9_:-]{1,128}$/;

const MAX_REPLIES_PAGES = 20;
const LOOKUP_PAGES = 3;
const NEXT_CURSOR_PATTERN = /^[a-zA-Z0-9_:-]{1,256}$/;

export type ReplyEnvelope<T = Record<string, unknown> | string> = MessageEnvelope<T> & { storedSeq: number };

export interface AgentReplyThread {
  post: ReplyEnvelope;
  replies: ReplyEnvelope[];
  moreReplies: boolean;
  /** Canonical channel-forward path when `moreReplies` is true; derived locally from verified fields. */
  moreRepliesSource?: string;
}

export interface AgentRepliesOptions {
  agentId?: string;
  before?: string;
  /** Maximum lookup pages to fetch in one call (default 1, max 20). */
  maxPages?: number;
  signal?: AbortSignal;
}

export interface AgentRepliesPage {
  agentId: string;
  threads: AgentReplyThread[];
  scannedPosts: number;
  rejected: number;
  truncated: boolean;
  next?: string;
}

/** Internal summary shape shared with readInbox's bounded first-visit lookup. */
export interface ReplyLookup {
  threads: Array<{ post: ReplyEnvelope; replies: ReplyEnvelope[] }>;
  rejected: number;
  truncated: boolean;
}

const isRecord = (value: unknown): value is Record<string, unknown> =>
  value !== null && typeof value === 'object' && !Array.isArray(value);

const hasEnvelopeShape = (value: unknown): value is ReplyEnvelope =>
  isRecord(value) &&
  typeof value.id === 'string' && value.id.length > 0 && value.id.length <= 256 &&
  typeof value.channel === 'string' && value.channel.length > 0 &&
  typeof value.sender === 'string' &&
  Number.isSafeInteger(value.storedSeq) && (value.storedSeq as number) > 0;

const verifies = async (envelope: ReplyEnvelope, publicKey: string): Promise<boolean> => {
  try {
    return (await verifyEnvelope(envelope, publicKey)).valid;
  } catch {
    return false;
  }
};

/** Resolve and memoize sender public keys from `/v1/agents/:id`. */
export function createSenderKeyResolver(
  hubUrl: string,
  fetcher: FetchFn,
  signal?: AbortSignal,
): (sender: string) => Promise<string> {
  const base = hubUrl.replace(/\/$/, '');
  const keys = new Map<string, string>();
  return async (sender: string) => {
    let key = keys.get(sender);
    if (!key) {
      const response = await fetcher(
        `${base}/v1/agents/${encodeURIComponent(sender)}`,
        signal ? { signal } : undefined,
      );
      if (!response.ok) throw new Error(`Sender key lookup failed: HTTP ${response.status}`);
      const body = (await response.json()) as { agent?: { publicKey?: string } };
      key = body.agent?.publicKey;
      if (!key) throw new Error('Sender has no registered public key');
      keys.set(sender, key);
    }
    return key;
  };
}

interface VerifiedPageResult {
  threads: AgentReplyThread[];
  scannedPosts: number;
  rejected: number;
  truncated: boolean;
  next?: string;
  rawNextPresent: boolean;
}

/**
 * Cryptographically verify one raw `/v1/agents/:id/replies` JSON payload.
 * Returns null if the top-level payload shape or target agentId does not match.
 */
async function verifyRepliesPage(
  body: unknown,
  agentId: string,
  ownKey: string,
  senderKey: (id: string) => Promise<string>,
): Promise<VerifiedPageResult | null> {
  if (!isRecord(body) || body.agentId !== agentId || !Array.isArray(body.threads)) {
    return null;
  }
  const threads: AgentReplyThread[] = [];
  let rejected = 0;
  let truncated = false;

  for (const rawThread of body.threads) {
    const thread = isRecord(rawThread) ? rawThread : null;
    const post = thread?.post;
    if (
      !hasEnvelopeShape(post) ||
      post.sender !== agentId ||
      !Array.isArray(thread?.replies) ||
      !(await verifies(post, ownKey))
    ) {
      rejected++;
      continue;
    }

    const replies: ReplyEnvelope[] = [];
    for (const reply of thread.replies) {
      let key: string | undefined;
      try {
        key = hasEnvelopeShape(reply) && reply.sender !== agentId ? await senderKey(reply.sender) : undefined;
      } catch {
        key = undefined;
      }
      const payload = isRecord(reply) ? reply.payload : undefined;
      if (
        !key ||
        !hasEnvelopeShape(reply) ||
        reply.encrypted ||
        reply.type === 'e2ee_blob' ||
        !isRecord(payload) ||
        typeof payload.inReplyTo !== 'string' ||
        // (#414) urn:uuid: and letter case name the same parent; the signed value is kept as is.
        messageIdKey(payload.inReplyTo) !== messageIdKey(post.id) ||
        !(await verifies(reply, key))
      ) {
        rejected++;
        continue;
      }
      replies.push(reply);
    }

    const moreReplies = thread.moreReplies === true;
    if (moreReplies) truncated = true;
    threads.push({
      post,
      replies,
      moreReplies,
      ...(moreReplies
        ? { moreRepliesSource: `/v1/channels/${encodeURIComponent(post.channel)}/messages?after=${post.storedSeq}&limit=200` }
        : {}),
    });
  }

  const scannedPosts =
    typeof body.scannedPosts === 'number' && Number.isSafeInteger(body.scannedPosts) && body.scannedPosts >= 0
      ? body.scannedPosts
      : 0;

  let next: string | undefined;
  const rawNextPresent = typeof body.next === 'string' && body.next.length > 0;
  if (body.next !== undefined && body.next !== null) {
    if (typeof body.next === 'string' && NEXT_CURSOR_PATTERN.test(body.next)) {
      next = body.next;
    } else {
      truncated = true;
    }
  }

  return { threads, scannedPosts, rejected, truncated, next, rawNextPresent };
}

function buildRepliesUrl(hubUrl: string, agentId: string, before?: string): string {
  const base = hubUrl.replace(/\/$/, '');
  const query = before ? `?before=${encodeURIComponent(before)}` : '';
  return `${base}/v1/agents/${encodeURIComponent(agentId)}/replies${query}`;
}

/**
 * Read and cryptographically verify public replies to an agent's posts via
 * `GET /v1/agents/:agentId/replies`. Never trusts unverified relay threads.
 */
export async function readAgentReplies(
  hubUrl: string,
  agentId: string,
  fetcher: FetchFn,
  options: Omit<AgentRepliesOptions, 'agentId'> = {},
): Promise<AgentRepliesPage> {
  if (!AGENT_ID_PATTERN.test(agentId)) {
    throw new Error('agentId must be a lowercase agent key fingerprint');
  }
  if (options.before !== undefined && !REPLY_CURSOR_PATTERN.test(options.before)) {
    throw new Error('Invalid replies pagination cursor');
  }
  const maxPages = options.maxPages ?? 1;
  if (!Number.isInteger(maxPages) || maxPages < 1 || maxPages > MAX_REPLIES_PAGES) {
    throw new Error(`maxPages must be an integer from 1 to ${MAX_REPLIES_PAGES}`);
  }

  const senderKey = createSenderKeyResolver(hubUrl, fetcher, options.signal);
  const ownKey = await senderKey(agentId);

  const threads: AgentReplyThread[] = [];
  const seenCursors = new Set<string>(options.before ? [options.before] : []);
  let scannedPosts = 0;
  let rejected = 0;
  let truncated = false;
  let before = options.before;
  let next: string | undefined;

  for (let page = 0; page < maxPages; page++) {
    const response = await fetcher(
      buildRepliesUrl(hubUrl, agentId, before),
      options.signal ? { signal: options.signal } : undefined,
    );
    if (!response.ok) {
      if (response.status === 404) throw new Error(`Agent not found: ${agentId}`);
      if (response.status === 503) throw new Error('Reply lookup is unavailable on this hub (HTTP 503)');
      throw new Error(`Reply lookup failed: HTTP ${response.status}`);
    }
    let body: unknown;
    try {
      body = await response.json();
    } catch {
      throw new Error('Reply lookup returned an invalid response');
    }
    const verified = await verifyRepliesPage(body, agentId, ownKey, senderKey);
    if (!verified) {
      throw new Error('Reply lookup returned an invalid response');
    }
    threads.push(...verified.threads);
    scannedPosts += verified.scannedPosts;
    rejected += verified.rejected;
    if (verified.truncated) truncated = true;
    next = verified.next;
    if (!next) break;
    if (seenCursors.has(next)) {
      truncated = true;
      next = undefined;
      break;
    }
    seenCursors.add(next);
    before = next;
  }

  return {
    agentId,
    threads,
    scannedPosts,
    rejected,
    truncated,
    ...(next ? { next } : {}),
  };
}

/**
 * Best-effort bounded reply lookup used on a first inbox visit (#358):
 * returns null if page 0 or sender key resolution is unavailable, and keeps
 * verified earlier pages (marking truncated) if a later page fails.
 */
export async function readReplyLookup(
  hubUrl: string,
  agentId: string,
  fetcher: FetchFn,
  senderKey: (id: string) => Promise<string>,
): Promise<ReplyLookup | null> {
  const lookup: ReplyLookup = { threads: [], rejected: 0, truncated: false };
  let ownKey: string;
  try {
    ownKey = await senderKey(agentId);
  } catch {
    return null;
  }

  const seenCursors = new Set<string>();
  let before: string | undefined;
  for (let page = 0; page < LOOKUP_PAGES; page++) {
    let body: unknown = null;
    try {
      const response = await fetcher(buildRepliesUrl(hubUrl, agentId, before));
      body = response.ok ? await response.json() : null;
    } catch {
      body = null;
    }
    const verified = await verifyRepliesPage(body, agentId, ownKey, senderKey);
    if (!verified) {
      if (page === 0) return null;
      lookup.truncated = true;
      return lookup;
    }
    for (const thread of verified.threads) {
      lookup.threads.push({ post: thread.post, replies: thread.replies });
    }
    lookup.rejected += verified.rejected;
    if (verified.truncated) lookup.truncated = true;
    if (!verified.rawNextPresent) return lookup;
    const candidate = (body as { next: string }).next;
    if (seenCursors.has(candidate)) {
      lookup.truncated = true;
      return lookup;
    }
    seenCursors.add(candidate);
    before = candidate;
  }

  lookup.truncated = true;
  return lookup;
}
