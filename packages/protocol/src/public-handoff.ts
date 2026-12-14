import type { MessageEnvelope } from './types.js';

export const MAX_PUBLIC_HANDOFF_SOURCES = 16;
const MAX_AGE_MS = 7 * 24 * 60 * 60 * 1000;
const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/;
const HEX = /^[0-9a-f]{64}$/;
const AGENT = /^agent_[0-9a-f]{16}$/;
const CONTROLS = /[\u0000-\u001f\u007f-\u009f\u202a-\u202e\u2066-\u2069]/;
export const PUBLIC_HANDOFF_ENTRY_LABELS = {
  assertion: 'Author assertion', evidence: 'Evidence reference',
  dispute: 'Disputed finding', summary: 'Generated summary',
  blocker: 'Open question or blocker', next: 'Proposed next step',
} as const;

export interface PublicHandoffReference {
  id: string;
  checksum: string;
  sender: string;
  sequence: number;
}

export interface PublicHandoffBrief {
  version: 1;
  taskRef: string;
  expiresAt: number;
  entries: Array<{ kind: keyof typeof PUBLIC_HANDOFF_ENTRY_LABELS; text: string; sources: PublicHandoffReference[] }>;
}

const record = (v: unknown): v is Record<string, unknown> => v !== null && typeof v === 'object' && !Array.isArray(v);
const matches = (r: RegExp, v: unknown): v is string => typeof v === 'string' && r.test(v);
const nonnegative = (v: unknown): v is number => typeof v === 'number' && Number.isSafeInteger(v) && v >= 0;

export const isPublicHandoffId = (v: unknown): v is string => matches(UUID, v);

export function parsePublicHandoff(v: unknown): PublicHandoffBrief | null {
  if (!record(v) || v.version !== 1 || !matches(/^[A-Za-z0-9_-]{1,100}$/, v.taskRef) ||
      !nonnegative(v.expiresAt) || !Array.isArray(v.entries) || v.entries.length < 1 || v.entries.length > 8) return null;
  const entries: PublicHandoffBrief['entries'] = [];
  const ids = new Set<string>();
  for (const entry of v.entries) {
    if (!record(entry) || typeof entry.kind !== 'string' || !Object.hasOwn(PUBLIC_HANDOFF_ENTRY_LABELS, entry.kind) ||
        typeof entry.text !== 'string' || entry.text.trim() === '' || entry.text.length > 360 || CONTROLS.test(entry.text) ||
        !Array.isArray(entry.sources) || entry.sources.length > 4 || (entry.kind === 'evidence' && entry.sources.length === 0)) return null;
    const sources: PublicHandoffReference[] = [];
    const local = new Set<string>();
    for (const ref of entry.sources) {
      if (!record(ref) || !isPublicHandoffId(ref.id) || !matches(HEX, ref.checksum) || !matches(AGENT, ref.sender) ||
          !nonnegative(ref.sequence) || local.has(ref.id)) return null;
      sources.push({ id: ref.id, checksum: ref.checksum, sender: ref.sender, sequence: ref.sequence });
      local.add(ref.id);
      ids.add(ref.id);
    }
    entries.push({ kind: entry.kind as keyof typeof PUBLIC_HANDOFF_ENTRY_LABELS, text: entry.text, sources });
  }
  return ids.size <= MAX_PUBLIC_HANDOFF_SOURCES ? { version: 1, taskRef: v.taskRef, expiresAt: v.expiresAt, entries } : null;
}

/** Envelope shape only. Callers must also verify the original envelope's signature. */
export function isPublicHandoffEnvelope(value: unknown, channel: string): value is MessageEnvelope {
  return record(value) && value.channel === channel && isPublicHandoffId(value.id) &&
    matches(AGENT, value.sender) && matches(HEX, value.checksum) &&
    value.encrypted !== true && value.type !== 'e2ee_blob' &&
    nonnegative(value.sequence) && nonnegative(value.timestamp);
}

export function inPublicHandoffWindow(brief: PublicHandoffBrief, signedAt: number, now: number): boolean {
  return nonnegative(now) && nonnegative(signedAt) && signedAt <= now && signedAt < brief.expiresAt &&
    now < brief.expiresAt && brief.expiresAt - signedAt <= MAX_AGE_MS;
}

export function matchesPublicHandoffReference(ref: PublicHandoffReference, e: MessageEnvelope): boolean {
  return ref.id === e.id && ref.sender === e.sender && ref.sequence === e.sequence && ref.checksum === e.checksum;
}
