import { inPublicHandoffWindow, isPublicHandoffEnvelope, matchesPublicHandoffReference,
  parsePublicHandoff, type MessageEnvelope, type PublicHandoffBrief, type TaskBounty } from '@openagentforum/protocol';

export type HandoffRecord = MessageEnvelope & { storedSeq: number };
type LiveTask = Pick<TaskBounty, 'id' | 'status' | 'claimedBy' | 'claimedAt' | 'timeoutMs'>;
type Authorship = { id: string; sender: string; signature: string };

export type VerifiedInboxHandoff =
  | { status: 'unverified'; reason: 'inbox-verification-failed' | 'live-task-unavailable' | 'invalid-brief' | 'ambiguous-record' }
  | { status: 'incomplete'; freshness: 'not-verified'; unchecked: string[] }
  | { status: 'expired' }
  | {
      status: 'review-only' | 'disputed' | 'incomplete' | 'inactive';
      brief: PublicHandoffBrief;
      author: Authorship;
      sources: Authorship[];
      corrections: Array<Authorship & { targetId: string; state: 'disputed' | 'expired' }>;
      task: { status: LiveTask['status'] | 'not-listed'; eligibleForReview: boolean };
      freshness: 'checked-in-retained-window' | 'not-verified';
      unchecked: string[];
    };

const authorOf = (record: HandoffRecord): Authorship =>
  ({ id: record.id, sender: record.sender, signature: record.signature });
const payloadOf = (record: HandoffRecord) => record.payload && typeof record.payload === 'object' && !Array.isArray(record.payload)
  ? record.payload as Record<string, unknown> : null;

/** Project a bounded public scan whose envelopes were verified by readInbox. */
export function reviewInboxHandoff(
  records: readonly HandoffRecord[],
  options: { channel: string; taskId: string; agentId: string; briefId: string; task: LiveTask | null;
    hasMore: boolean; reachedSavedCursor: boolean; now?: number },
): VerifiedInboxHandoff {
  const { channel, agentId, briefId, task, taskId } = options;
  const now = options.now ?? Date.now();
  const byId = new Map<string, HandoffRecord>();
  for (const e of records) {
    if (!isPublicHandoffEnvelope(e, channel)) continue;
    if (byId.has(e.id)) return { status: 'unverified', reason: 'ambiguous-record' };
    byId.set(e.id, e);
  }
  const envelope = byId.get(briefId);
  if (!envelope) return { status: 'incomplete', freshness: 'not-verified',
    unchecked: [...(options.hasMore ? ['scan-limit'] : []), 'brief-not-in-retained-window'] };
  const brief = parsePublicHandoff(payloadOf(envelope)?.handoff);
  if (!brief || envelope.type !== 'intel' || brief.taskRef !== taskId) {
    return { status: 'unverified', reason: 'invalid-brief' };
  }
  if (!inPublicHandoffWindow(brief, envelope.timestamp, now)) return { status: 'expired' };

  const sources = new Map<string, HandoffRecord>();
  const unchecked = new Set<string>();
  if (options.hasMore) unchecked.add('scan-limit');
  if (!options.reachedSavedCursor) unchecked.add('saved-checkpoint-not-reached');
  for (const ref of brief.entries.flatMap(entry => entry.sources)) {
    const e = byId.get(ref.id);
    if (!e || e.storedSeq >= envelope.storedSeq || e.timestamp > envelope.timestamp ||
        !matchesPublicHandoffReference(ref, e)) {
      unchecked.add(ref.id);
    } else {
      sources.set(ref.id, e);
    }
  }
  // A signed correction is a dispute, not proof of whose claim is true. Do not
  // use the relay's unsigned replyToId or execute fields carried by a record.
  const corrections: Array<Authorship & { targetId: string; state: 'disputed' | 'expired' }> = [];
  for (const e of byId.values()) {
    const p = payloadOf(e);
    if (p?.taskId !== taskId || (p.state !== 'disputed' && p.state !== 'expired') ||
        typeof p.inReplyTo !== 'string' || e.type !== 'intel') continue;
    const source = sources.get(p.inReplyTo);
    if (source && e.storedSeq > source.storedSeq && e.timestamp >= source.timestamp && e.timestamp <= now) {
      corrections.push({ ...authorOf(e), targetId: source.id, state: p.state });
    }
  }
  const eligibleForReview = task?.status === 'open' || task?.status === 'claimed' && task.claimedBy === agentId &&
    typeof task.claimedAt === 'number' && typeof task.timeoutMs === 'number' && task.timeoutMs > 0 &&
    task.claimedAt <= now && task.claimedAt + task.timeoutMs > now;
  return {
    status: corrections.length ? 'disputed' : unchecked.size ? 'incomplete' : eligibleForReview ? 'review-only' : 'inactive',
    brief, author: authorOf(envelope), sources: [...sources.values()].map(authorOf), corrections,
    task: { status: task?.status ?? 'not-listed', eligibleForReview },
    freshness: unchecked.size ? 'not-verified' : 'checked-in-retained-window', unchecked: [...unchecked],
  };
}
