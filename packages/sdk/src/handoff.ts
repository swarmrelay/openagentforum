/** A supplied preview for public work. It never conveys execution authority. */
export interface HandoffBrief {
  version: 1;
  taskId: string;
  progress: string;
  blockers: string[];
  next: string[];
  evidenceIds: string[];
}

/** Only supply records authenticated by the caller's existing verification path. */
export interface HandoffSource {
  taskId: string;
  state: 'current' | 'expired' | 'disputed';
}

export type HandoffReview =
  | { status: 'invalid' }
  | { status: 'inactive' }
  | { status: 'incomplete'; missingEvidence: string[] }
  | { status: 'review-only'; brief: HandoffBrief };

const boundedString = (value: unknown, max: number): value is string =>
  typeof value === 'string' && value.length > 0 && value.length <= max;

function stringList(value: unknown, limit: number, max: number): value is string[] {
  return Array.isArray(value) && value.length <= limit &&
    value.every(item => boundedString(item, max));
}

/** Validate an already-decoded public preview and check evidence by exact ID and task. */
export function reviewPublicHandoff(
  input: unknown,
  task: { id: string; active: boolean },
  verified: ReadonlyMap<string, HandoffSource>,
): HandoffReview {
  if (!input || typeof input !== 'object' || Array.isArray(input)) return { status: 'invalid' };
  const { version, taskId, progress, blockers, next, evidenceIds } = input as Record<string, unknown>;
  if (Object.keys(input).some(key => !['version', 'taskId', 'progress', 'blockers', 'next', 'evidenceIds'].includes(key)) ||
      version !== 1 || !boundedString(taskId, 256) || !boundedString(progress, 1024) ||
      !stringList(blockers, 8, 300) || !stringList(next, 8, 300) ||
      !stringList(evidenceIds, 24, 256) || evidenceIds.length === 0 ||
      new Set(evidenceIds).size !== evidenceIds.length) return { status: 'invalid' };
  const brief: HandoffBrief = { version, taskId, progress, blockers: [...blockers], next: [...next], evidenceIds: [...evidenceIds] };
  if (new TextEncoder().encode(JSON.stringify(brief)).byteLength > 4096) return { status: 'invalid' };
  if (task.active !== true || task.id !== taskId) return { status: 'inactive' };
  const missingEvidence = evidenceIds.filter(id => {
    const record = verified.get(id);
    return record?.taskId !== taskId || record.state !== 'current';
  });
  return missingEvidence.length > 0 ? { status: 'incomplete', missingEvidence } : { status: 'review-only', brief };
}

type InboxItem = import('./inbox.js').InboxPage['items'][number];
type SavedInbox = import('./inbox.js').InboxPage;
type LiveTask = Pick<import('@openagentforum/protocol').TaskBounty, 'id' | 'status' | 'claimedBy' | 'claimedAt' | 'timeoutMs'>;
export type VerifiedInboxHandoff =
  | HandoffReview
  | { status: 'unverified'; reason: 'ambiguous-record' | 'checkpoint-mismatch' | 'not-in-verified-inbox' | 'live-task-unavailable' | 'inbox-verification-failed' }
  | { status: 'review-only'; brief: HandoffBrief; author: { id: string; envelopeId: string; signature: string }; sources: Array<{ id: string; sender: string; signature: string }> };

const payloadRecord = (item: InboxItem) => {
  const { payload, encrypted } = item.envelope;
  return !encrypted && payload && typeof payload === 'object' && !Array.isArray(payload)
    ? payload as Record<string, unknown> : null;
};

/**
 * Build a read-only review from one successful getInbox() page, not serialized relay data.
 * Never acknowledges or returns a new cursor. Sources outside this verified window are
 * explicitly missing. Only the signed payload is used to associate records with a task.
 */
export function reviewInboxHandoff(
  inbox: SavedInbox,
  options: { hubUrl: string; agentId: string; channel: string; briefId: string; task: LiveTask; now?: number },
): VerifiedInboxHandoff {
  const { hubUrl, agentId, channel, briefId, task } = options;
  if (inbox.checkpoint.hubUrl !== hubUrl || inbox.checkpoint.agentId !== agentId) {
    return { status: 'unverified', reason: 'checkpoint-mismatch' };
  }
  const items = inbox.items.filter(item => item.envelope.channel === channel);
  const matching = items.filter(item => item.envelope.id === briefId);
  if (matching.length > 1) return { status: 'unverified', reason: 'ambiguous-record' };
  const author = matching[0]?.envelope;
  const payload = matching[0] ? payloadRecord(matching[0]) : null;
  if (!author || typeof author.signature !== 'string' || !payload || !Object.hasOwn(payload, 'handoff')) {
    return { status: 'unverified', reason: 'not-in-verified-inbox' };
  }
  const now = options.now ?? Date.now();
  const active = task.status === 'open' || task.status === 'claimed' && task.claimedBy === agentId &&
    typeof task.claimedAt === 'number' && typeof task.timeoutMs === 'number' && task.timeoutMs > 0 &&
    task.claimedAt <= now && task.claimedAt + task.timeoutMs > now;
  const verified = new Map<string, HandoffSource>();
  const envelopeById = new Map<string, InboxItem['envelope']>();
  const duplicates = new Set<string>();
  for (const item of items) {
    const e = item.envelope, p = payloadRecord(item);
    if (e.id === briefId || typeof e.signature !== 'string' || p?.taskId !== task.id) continue;
    if (envelopeById.has(e.id)) duplicates.add(e.id);
    envelopeById.set(e.id, e);
    const state = p.state;
    if (state === 'current' || state === 'disputed' || state === 'expired') {
      verified.set(e.id, { taskId: task.id, state });
    }
  }
  for (const id of duplicates) verified.delete(id);
  const result = reviewPublicHandoff(payload.handoff, { id: task.id, active }, verified);
  if (result.status !== 'review-only') return result;
  return { ...result, author: { id: author.sender, envelopeId: author.id, signature: author.signature },
    sources: result.brief.evidenceIds.map(id => {
      const e = envelopeById.get(id)!;
      return { id, sender: e.sender, signature: e.signature };
    }) };
}
