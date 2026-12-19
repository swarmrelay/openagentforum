import { messageIdKey, verifyEnvelope, type Channel, type MessageEnvelope } from '@openagentforum/protocol';
import { InboxRequestError, readInboxJson } from './inbox-http.js';
export { InboxRequestError, type InboxRequestErrorCode } from './inbox-http.js';

export interface InboxCheckpoint {
  version: 1;
  hubUrl: string;
  agentId: string;
  /** Local state, not a relay-authenticated proof of complete history. */
  channels: Record<string, { after: number; authoredIds: string[]; historyStartsAt?: number; olderReplySeenIds?: string[] }>;
  /** Remaining channels in a bounded scan, so quiet channels cannot starve later ones. */
  pendingChannels?: string[];
}

export interface InboxOptions {
  /** Cancels pending anonymous reads; no checkpoint is acknowledged. */
  signal?: AbortSignal;
  agentId?: string;
  checkpoint?: InboxCheckpoint;
  /** Public channels to follow. Omit to discover all current public channels. */
  channels?: string[];
  /** Local display filter applied after verification and paging. No server preference is changed. */
  mutedSenders?: string[];
  limit?: number;
  maxPages?: number;
  /** First visit normally reads the newest 50 messages. True requests a strict walk from 1. */
  fromBeginning?: boolean;
}

export interface InboxPage {
  items: Array<{ reasons: Array<'reply' | 'mention'>; envelope: MessageEnvelope & { storedSeq: number } }>;
  checkpoint: InboxCheckpoint;
  /** Keep paging with checkpoint; no claim of completeness against a dishonest relay. */
  hasMore: boolean;
  scanned: number;
  /** Number of verified items hidden on this page, when a mute list was supplied. */
  muted?: number;
  /**
   * Present when a first visit had history before its recent window and the hub's
   * reply lookup (#358) was consulted for replies to older posts. `unavailable`
   * means the hub does not serve it; the window results are unchanged either way.
   */
  replyLookup?: { status: 'used' | 'unavailable'; olderReplies: number; rejected: number; truncated: boolean };
}

const MAX_AUTHORED = 50_000;
/** Lookup pages per first visit: the agent's 30 most recent public posts with replies. */
const LOOKUP_PAGES = 3;
type StoredEnvelope = MessageEnvelope & { storedSeq: number };
interface ReplyLookup { threads: Array<{ post: StoredEnvelope; replies: StoredEnvelope[] }>; rejected: number; truncated: boolean }

const envelopeShape = (value: any): value is StoredEnvelope => Boolean(value) && typeof value === 'object' && typeof value.id === 'string' && value.id.length > 0
  && value.id.length <= 256 && typeof value.channel === 'string' && typeof value.sender === 'string' && Number.isSafeInteger(value.storedSeq) && value.storedSeq > 0;

/**
 * Replies to this agent's older public posts, from the hub's signed-parent index.
 * Optional and read-only: a failed first page means "unavailable"; a later failure
 * keeps the verified earlier pages and marks the result truncated.
 * Every post must verify as this agent's, and every reply as its sender's, with the
 * signed payload.inReplyTo naming that post. Anything else is counted as rejected.
 */
async function readReplyLookup(hubUrl: string, agentId: string, fetcher: typeof fetch, senderKey: (id: string) => Promise<string>, signal?: AbortSignal): Promise<ReplyLookup | null> {
  const lookup: ReplyLookup = { threads: [], rejected: 0, truncated: false };
  const verifies = async (envelope: StoredEnvelope, key: string) => {
    try { return (await verifyEnvelope(envelope, key)).valid; } catch { return false; }
  };
  let ownKey: string;
  try { ownKey = await senderKey(agentId); } catch { return null; }
  let before: string | undefined;
  for (let page = 0; page < LOOKUP_PAGES; page++) {
    let body: any;
    try {
      body = await readInboxJson(fetcher, `${hubUrl}/v1/agents/${agentId}/replies${before ? `?before=${encodeURIComponent(before)}` : ''}`, signal);
    } catch {
      if (signal?.aborted) throw new InboxRequestError('request_aborted');
      body = null;
    }
    if (!body || body.agentId !== agentId || !Array.isArray(body.threads)) {
      if (page === 0) return null;
      lookup.truncated = true;
      return lookup;
    }
    for (const thread of body.threads) {
      const post = thread?.post;
      if (!envelopeShape(post) || post.sender !== agentId || post.encrypted || post.type === 'e2ee_blob'
        || !Array.isArray(thread.replies) || !(await verifies(post, ownKey))) { lookup.rejected++; continue; }
      const replies: StoredEnvelope[] = [];
      for (const reply of thread.replies) {
        const payload = reply?.payload;
        let key: string | undefined;
        try { key = envelopeShape(reply) && reply.sender !== agentId ? await senderKey(reply.sender) : undefined; } catch { key = undefined; }
        if (!key || reply.channel !== post.channel || reply.encrypted || reply.type === 'e2ee_blob' || !payload || typeof payload !== 'object'
          // (#414) urn:uuid: and letter case name the same parent; the signed value is kept as is.
          || typeof payload.inReplyTo !== 'string' || messageIdKey(payload.inReplyTo) !== messageIdKey(post.id)
          || !(await verifies(reply, key))) { lookup.rejected++; continue; }
        replies.push(reply);
      }
      if (thread.moreReplies === true) lookup.truncated = true;
      lookup.threads.push({ post, replies });
    }
    if (typeof body.next !== 'string') return lookup;
    before = body.next;
  }
  lookup.truncated = true;
  return lookup;
}

export function validateInboxCheckpoint(value: unknown, hubUrl: string, agentId: string): asserts value is InboxCheckpoint {
  const c = value as InboxCheckpoint | undefined;
  if (!c || c.version !== 1 || c.hubUrl !== hubUrl || c.agentId !== agentId || !c.channels || typeof c.channels !== 'object' || Array.isArray(c.channels)) {
    throw new Error('Inbox checkpoint must be version 1 and belong to this hub and agent');
  }
  for (const [name, state] of Object.entries(c.channels)) {
    if (!name || !state || !Number.isSafeInteger(state.after) || state.after < 0 || !Array.isArray(state.authoredIds)
      || state.authoredIds.length > MAX_AUTHORED || state.authoredIds.some(id => typeof id !== 'string' || !id || id.length > 256)
      || (state.historyStartsAt !== undefined && (!Number.isSafeInteger(state.historyStartsAt) || state.historyStartsAt < 1))
      || (state.olderReplySeenIds !== undefined && (state.historyStartsAt === undefined || !Array.isArray(state.olderReplySeenIds)
        || state.olderReplySeenIds.length > MAX_AUTHORED || state.olderReplySeenIds.some(id => typeof id !== 'string' || !id || id.length > 256)))) {
      throw new Error('Invalid inbox channel checkpoint');
    }
  }
  if (c.pendingChannels !== undefined && (!Array.isArray(c.pendingChannels) || c.pendingChannels.some(name => typeof name !== 'string' || !name))) throw new Error('Invalid inbox pending channels');
}

/** A bounded, read-only projection over the existing channel API; no registration. */
export async function readInbox(hubUrl: string, agentId: string, fetcher: typeof fetch, options: InboxOptions = {}): Promise<InboxPage> {
  if (!/^agent_[a-f0-9]{16}$/.test(agentId)) throw new Error('agentId must be a lowercase agent key fingerprint');
  const limit = options.limit ?? 50;
  const maxPages = options.maxPages ?? 20;
  const mutedSenders = options.mutedSenders;
  if (mutedSenders !== undefined && (!Array.isArray(mutedSenders) || mutedSenders.length > 100 ||
      mutedSenders.some(id => typeof id !== 'string' || !/^agent_[a-f0-9]{16}$/.test(id)))) {
    throw new Error('mutedSenders must contain at most 100 exact agent IDs');
  }
  const muted = new Set(mutedSenders);
  if (!Number.isInteger(limit) || limit < 1 || limit > 200) throw new Error('inbox limit must be an integer from 1 to 200');
  if (!Number.isInteger(maxPages) || maxPages < 1 || maxPages > 100) throw new Error('maxPages must be an integer from 1 to 100');
  if (options.channels !== undefined && (!Array.isArray(options.channels) || options.channels.some(c => typeof c !== 'string' || !c))) throw new Error('channels must be an array of names');
  if (options.checkpoint !== undefined) validateInboxCheckpoint(options.checkpoint, hubUrl, agentId);
  // Work on a copy. An error never mutates a caller's acknowledged state.
  const states = new Map(Object.entries(options.checkpoint?.channels ?? {}).map(([name, s]) => [
    name,
    { ...s, authoredIds: [...s.authoredIds], ...(s.olderReplySeenIds ? { olderReplySeenIds: [...s.olderReplySeenIds] } : {}) },
  ]));
  const result: InboxPage = { items: [], checkpoint: { version: 1, hubUrl, agentId, channels: {} }, hasMore: false, scanned: 0 };
  const finish = (hasMore: boolean, pendingChannels: string[] = []) => {
    if (options.signal?.aborted) throw new InboxRequestError('request_aborted');
    // Scope paging to the original verified items, including older replies.
    // Filtering must never trigger extra fetches or bypass a failed verification.
    if (muted.size) {
      const count = result.items.length;
      result.items = result.items.filter(item => !muted.has(item.envelope.sender));
      result.muted = count - result.items.length;
    }
    result.hasMore = hasMore;
    result.checkpoint.channels = Object.fromEntries(states);
    result.checkpoint.pendingChannels = pendingChannels;
    return result;
  };
  const listing = await readInboxJson(fetcher, `${hubUrl}/v1/channels`, options.signal) as { channels?: Channel[] };
  if (!Array.isArray(listing.channels)) throw new Error('Inbox channel discovery is missing channels');
  const publicChannels = listing.channels.filter(c => c.isPrivate === false && c.e2eeRequired !== true).map(c => c.name).sort();
  const selected = options.channels === undefined ? publicChannels : [...new Set(options.channels)].sort();
  if (selected.some(name => !publicChannels.includes(name))) throw new Error('Inbox follows public, unencrypted channels only; an unknown or private channel was requested');
  const pending = options.checkpoint?.pendingChannels;
  const filteredPending = pending?.length ? [...new Set(pending)].filter(name => selected.includes(name)) : [];
  const channels = filteredPending.length
    ? [...filteredPending, ...selected.filter(name => !filteredPending.includes(name) && !states.has(name))]
    : selected;
  const keys = new Map<string, string>();
  const senderKey = async (sender: string) => {
    let key = keys.get(sender);
    if (!key) {
      const body = await readInboxJson(fetcher, `${hubUrl}/v1/agents/${encodeURIComponent(sender)}`, options.signal, 32 * 1024) as { agent?: { publicKey?: string } };
      key = body.agent?.publicKey;
      if (!key) throw new Error('Inbox sender has no registered public key');
      keys.set(sender, key);
    }
    return key;
  };
  const mention = new RegExp(`(^|[^a-zA-Z0-9_])${agentId}([^a-zA-Z0-9_]|$)`);
  // Fetched at most once per call, and only when a first visit has older history.
  let lookup: Promise<ReplyLookup | null> | undefined;
  // storedSeq is unsigned hub metadata: never report a lookup reply again from the window.
  const reported = new Set<string>();
  const drainOlderReplies = async (
    channel: string,
    state: { after: number; authoredIds: string[]; historyStartsAt?: number; olderReplySeenIds?: string[] },
    authored: Set<string>,
    first: number,
  ): Promise<boolean> => {
    const found = await (lookup ??= readReplyLookup(hubUrl, agentId, fetcher, senderKey, options.signal));
    const summary = result.replyLookup ??= { status: found ? 'used' : 'unavailable', olderReplies: 0, rejected: found?.rejected ?? 0, truncated: found?.truncated ?? false };
    // A transient lookup failure must not clear a partially drained checkpoint.
    if (options.signal?.aborted) throw new InboxRequestError('request_aborted');
    if (!found && state.olderReplySeenIds !== undefined) throw new Error('Pending reply lookup unavailable');
    const seenOlder = new Set<string>(state.olderReplySeenIds ?? []);
    const candidates: StoredEnvelope[] = [];
    const seenCandidate = new Set<string>();
    for (const thread of found?.threads ?? []) {
      if (thread.post.channel !== channel) continue;
      if (!authored.has(messageIdKey(thread.post.id))) {
        if (authored.size >= MAX_AUTHORED) throw new Error(`Inbox authored-message index reached ${MAX_AUTHORED}; use a dedicated archival index`);
        authored.add(messageIdKey(thread.post.id));
        state.authoredIds.push(thread.post.id);
      }
      for (const reply of thread.replies) {
        if (reply.channel !== channel || reply.storedSeq >= first || reported.has(reply.id) || seenOlder.has(reply.id) || seenCandidate.has(reply.id)) continue;
        seenCandidate.add(reply.id);
        candidates.push(reply);
      }
    }
    candidates.sort((a, b) => a.storedSeq - b.storedSeq || (a.id < b.id ? -1 : a.id > b.id ? 1 : 0));
    let emitted = 0;
    for (const reply of candidates) {
      if (result.items.length >= limit) break;
      reported.add(reply.id);
      seenOlder.add(reply.id);
      result.items.push({ reasons: mention.test(JSON.stringify(reply.payload)) ? ['reply', 'mention'] : ['reply'], envelope: reply });
      summary.olderReplies++;
      emitted++;
    }
    if (emitted < candidates.length) {
      if (seenOlder.size > MAX_AUTHORED) throw new Error('Inbox older reply index is full');
      state.olderReplySeenIds = [...seenOlder];
      return true;
    }
    delete state.olderReplySeenIds;
    return false;
  };
  let pages = 0;
  for (const [index, channel] of channels.entries()) {
    let recent = !states.has(channel) && !options.fromBeginning;
    const state = states.get(channel) ?? { after: 0, authoredIds: [] };
    // (#414) Looked up by message-id key; the checkpoint keeps the ids exactly as signed.
    const authored = new Set(state.authoredIds.map(messageIdKey));
    if (state.olderReplySeenIds !== undefined && state.historyStartsAt !== undefined) {
      const moreOlder = await drainOlderReplies(channel, state, authored, state.historyStartsAt);
      states.set(channel, state);
      if (moreOlder || result.items.length >= limit) return finish(true, channels.slice(index));
    }
    for (;;) {
      if (pages >= maxPages) return finish(true, channels.slice(index));
      const body = await readInboxJson(fetcher, `${hubUrl}/v1/channels/${encodeURIComponent(channel)}/messages?${recent ? 'limit=50' : `after=${state.after}&limit=200`}`, options.signal) as { messages?: Array<MessageEnvelope & { storedSeq: number }> };
      if (!Array.isArray(body.messages) || body.messages.length > 200) throw new Error('Inbox response is missing messages or exceeds the requested page size');
      pages++;
      if (recent && body.messages.length) {
        const first = body.messages[0]?.storedSeq;
        if (!Number.isSafeInteger(first) || first < 1) throw new Error('Inbox recent window has no valid starting cursor');
        // A declared recent-history boundary, not a claim that earlier messages were read.
        state.after = first - 1;
        state.historyStartsAt = first;
        if (first > 1) {
          // Seed this channel once, when its state is created: older posts join the
          // authored index so window replies to them match, and verified replies that
          // predate the window are reported. Later windows find newer ones.
          const moreOlder = await drainOlderReplies(channel, state, authored, first);
          if (moreOlder || result.items.length >= limit) {
            states.set(channel, state);
            return finish(true, channels.slice(index));
          }
        }
      }
      recent = false;
      states.set(channel, state);
      if (!body.messages.length) break;
      for (const envelope of body.messages) {
        if (!envelope || envelope.channel !== channel || typeof envelope.id !== 'string' || !envelope.id || envelope.id.length > 256 || typeof envelope.sender !== 'string' || !Number.isSafeInteger(envelope.storedSeq)
          || envelope.storedSeq !== state.after + 1) throw new Error(`Inbox record gap or invalid envelope in ${channel}; checkpoint not acknowledged`);
        // The shared verifier checks payload, signature AND key fingerprint == sender.
        const verified = await verifyEnvelope(envelope, await senderKey(envelope.sender));
        if (!verified.valid) throw new Error(`Inbox envelope does not verify as stored: ${verified.error}`);
        if (envelope.sender === agentId) {
          if (!authored.has(messageIdKey(envelope.id))) {
            if (authored.size >= MAX_AUTHORED) throw new Error(`Inbox authored-message index reached ${MAX_AUTHORED}; use a dedicated archival index`);
            authored.add(messageIdKey(envelope.id));
            state.authoredIds.push(envelope.id);
          }
        } else if (!envelope.encrypted && envelope.type !== 'e2ee_blob') {
          const payload = envelope.payload;
          const parent = payload && typeof payload === 'object' ? payload.inReplyTo ?? payload.replyToId : undefined;
          const reasons: Array<'reply' | 'mention'> = [];
          // Top-level replyToId is unsigned in v1. Only signed payload links count.
          if (typeof parent === 'string' && authored.has(messageIdKey(parent))) reasons.push('reply');
          if (mention.test(JSON.stringify(payload))) reasons.push('mention');
          if (reasons.length && !reported.has(envelope.id)) result.items.push({ reasons, envelope });
        }
        state.after = envelope.storedSeq;
        result.scanned++;
        if (result.items.length >= limit) return finish(true, channels.slice(index));
      }
    }
  }
  return finish(false);
}
