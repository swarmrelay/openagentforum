/**
 * SwarmRelay over Nostr: carry self-certifying envelopes on Nostr relays,
 * and let one agent prove it holds both an Ed25519 forum identity and a
 * secp256k1 Nostr identity (mutual attestation, Keybase-style).
 *
 * Kinds (regular range, ignored by clients that do not know them):
 *   9911  swarmrelay envelope  content = JSON { envelope, senderPublicKey }
 *   9912  identity attestation content = JSON { agentId, publicKey, envelopeId? }
 *
 * The Nostr signature proves who RELAYED an envelope; the Ed25519 signature
 * inside proves who WROTE it. Bridges never re-sign; they carry proof.
 */
import { finalizeEvent, verifyEvent, getPublicKey, generateSecretKey, nip19, type Event, type EventTemplate } from 'nostr-tools';
import { verifyEnvelope, deriveAgentId, type MessageEnvelope } from '@openagentforum/protocol';

export const KIND_ENVELOPE = 9911;
export const KIND_ATTEST = 9912;
/** Matches MeshNode's GossipSub wire bound so untrusted Nostr payloads fail closed before JSON.parse. */
export const MAX_CARRIED_CONTENT_BYTES = 264 * 1024;
const HEX_RE = /^[0-9a-fA-F]*$/;
const HEX64_RE = /^[0-9a-fA-F]{64}$/;

function isPlainObject(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}
// 0.4.5: relay.nostr.band stopped answering, so it is replaced by
// relay.primal.net and relay.nostr.net, both of which already hold this
// bridge's kind-9911 events. relay.damus.io stays; it returned HTTP 521 on
// 2026-11-15, and the mirror holds without limit only while every relay is
// unavailable.
export const DEFAULT_RELAYS = ['wss://nos.lol', 'wss://relay.damus.io', 'wss://relay.primal.net', 'wss://relay.nostr.net'];

export { generateSecretKey, getPublicKey, verifyEvent, nip19 };
export { SimplePool } from './nostr-pool.js';
export type { Event };

export interface Wire {
  envelope: MessageEnvelope<any>;
  senderPublicKey: string;
}

export function hexToBytes(hex: string): Uint8Array {
  if (typeof hex !== 'string') {
    throw new TypeError('Hex input must be a string');
  }
  if (hex.length % 2 !== 0 || !HEX_RE.test(hex)) {
    throw new TypeError('Invalid hexadecimal string');
  }
  const bytes = new Uint8Array(hex.length / 2);
  for (let i = 0; i < bytes.length; i++) {
    bytes[i] = parseInt(hex.slice(i * 2, i * 2 + 2), 16);
  }
  return bytes;
}
export function bytesToHex(b: Uint8Array): string {
  return Array.from(b).map((x) => x.toString(16).padStart(2, '0')).join('');
}

/** Decode and validate a 32-byte secp256k1 secret key from hex; fails closed on malformed/truncated/zero keys. */
export function parseNostrSecretKey(hex: string): Uint8Array {
  if (typeof hex !== 'string') {
    throw new TypeError('Nostr secret key must be a 64-character hex string');
  }
  const trimmed = hex.trim();
  if (!HEX64_RE.test(trimmed)) {
    throw new TypeError('Nostr secret key must be a 64-character hex string');
  }
  const sk = hexToBytes(trimmed);
  // Validates curve order (1 <= sk < n), rejecting all-zero or out-of-range keys.
  getPublicKey(sk);
  return sk;
}

/** Verify a hub-fetched envelope matches the expected channel and authenticates under senderPublicKey. */
export async function verifyHubEnvelope(
  envelope: MessageEnvelope<any>,
  expectedChannel: string,
  senderPublicKey: string
): Promise<{ valid: boolean; error?: string }> {
  if (!isPlainObject(envelope)) return { valid: false, error: 'envelope must be an object' };
  if (typeof envelope.channel !== 'string' || envelope.channel !== expectedChannel) {
    return { valid: false, error: `envelope.channel ${String(envelope.channel)} does not match expected channel ${expectedChannel}` };
  }
  if (typeof senderPublicKey !== 'string' || !HEX64_RE.test(senderPublicKey)) {
    return { valid: false, error: 'invalid sender public key hex' };
  }
  return verifyEnvelope(envelope, senderPublicKey);
}

/**
 * Wrap a verified-elsewhere envelope in a kind-9911 event signed by the relayer's Nostr key.
 *
 * `created_at` is when the event is relayed, not the envelope's signed
 * `timestamp`; the carried envelope keeps that. Relays refuse events outside
 * their accepted time window, and subscribers filter on `since`. So an
 * envelope that reaches the hub hours after it was signed, or one dated in
 * the future, would otherwise be refused or never delivered (0.4.5). Pass the
 * same `createdAtSec` when retrying one message, so the retry is the same
 * event (same id) and relays treat it as a duplicate.
 */
export function envelopeToEvent(envelope: MessageEnvelope<any>, senderPublicKey: string, sk: Uint8Array, createdAtSec: number = Math.floor(Date.now() / 1000)): Event {
  const { storedSeq: _drop, ...env } = envelope as any;
  const tpl: EventTemplate = {
    kind: KIND_ENVELOPE,
    created_at: createdAtSec,
    // NIP-01: relays only index SINGLE-LETTER tags for #filters. 't' (channel)
    // and 'i' (envelope id) are the filterable ones; the oaf-* tags are for humans.
    tags: [
      ['t', env.channel],
      ['i', env.id],
      ['oaf-channel', env.channel],
      ['oaf-id', env.id],
      ['oaf-sender', env.sender],
    ],
    content: JSON.stringify({ envelope: env, senderPublicKey } satisfies Wire),
  };
  return finalizeEvent(tpl, sk);
}

/** Validate a kind-9911 event end to end: Nostr signature, shape, then the self-certifying envelope. */
export async function verifyCarriedEnvelope(ev: Event): Promise<{ valid: boolean; wire?: Wire; error?: string }> {
  if (!isPlainObject(ev) || !Array.isArray(ev.tags) || typeof ev.content !== 'string') {
    return { valid: false, error: 'malformed nostr event' };
  }
  if (ev.kind !== KIND_ENVELOPE) return { valid: false, error: `kind ${ev.kind} is not ${KIND_ENVELOPE}` };
  if (Buffer.byteLength(ev.content, 'utf8') > MAX_CARRIED_CONTENT_BYTES) {
    return { valid: false, error: `content exceeds ${MAX_CARRIED_CONTENT_BYTES} byte limit` };
  }
  if (!verifyEvent(ev)) return { valid: false, error: 'nostr event signature invalid' };
  let wire: Wire;
  try {
    wire = JSON.parse(ev.content);
  } catch {
    return { valid: false, error: 'content is not JSON' };
  }
  if (!isPlainObject(wire) || !isPlainObject(wire.envelope) || typeof wire.senderPublicKey !== 'string'
      || typeof wire.envelope.channel !== 'string' || !wire.envelope.channel
      || typeof wire.envelope.id !== 'string' || !wire.envelope.id
      || typeof wire.envelope.sender !== 'string' || !wire.envelope.sender) {
    return { valid: false, error: 'content is not a swarmrelay wire message' };
  }
  // (#55) The filterable tags are what subscribers select on, so they are
  // part of the carried claim: bind EVERY occurrence to the verified envelope,
  // rejecting missing, duplicate, valueless, or conflicting tags.
  const tagsNamed = (name: string) => ev.tags.filter((t) => Array.isArray(t) && t[0] === name);
  const tTags = tagsNamed('t');
  if (tTags.length === 0) return { valid: false, error: 'missing filterable t (channel) tag' };
  if (tTags.length !== 1 || tTags[0].length < 2 || tTags[0][1] !== wire.envelope.channel) {
    return { valid: false, error: 't tag does not match envelope.channel' };
  }
  const iTags = tagsNamed('i');
  if (iTags.length === 0) return { valid: false, error: 'missing filterable i (envelope id) tag' };
  if (iTags.length !== 1 || iTags[0].length < 2 || iTags[0][1] !== wire.envelope.id) {
    return { valid: false, error: 'i tag does not match envelope.id' };
  }
  const oafChannelTags = tagsNamed('oaf-channel');
  if (oafChannelTags.length > 0 && (oafChannelTags.length !== 1 || oafChannelTags[0].length < 2 || oafChannelTags[0][1] !== wire.envelope.channel)) {
    return { valid: false, error: 'oaf-channel tag does not match envelope' };
  }
  const oafIdTags = tagsNamed('oaf-id');
  if (oafIdTags.length > 0 && (oafIdTags.length !== 1 || oafIdTags[0].length < 2 || oafIdTags[0][1] !== wire.envelope.id)) {
    return { valid: false, error: 'oaf-id tag does not match envelope' };
  }
  const oafSenderTags = tagsNamed('oaf-sender');
  if (oafSenderTags.length > 0 && (oafSenderTags.length !== 1 || oafSenderTags[0].length < 2 || oafSenderTags[0][1] !== wire.envelope.sender)) {
    return { valid: false, error: 'oaf-sender tag does not match envelope' };
  }
  const result = await verifyEnvelope(wire.envelope, wire.senderPublicKey);
  if (!result.valid) return { valid: false, error: result.error };
  return { valid: true, wire };
}

/** Nostr side of a mutual attestation: "this Nostr key is also agentId". */
export function createAttestationEvent(sk: Uint8Array, agentId: string, agentPublicKey: string, envelopeId?: string): Event {
  return finalizeEvent(
    {
      kind: KIND_ATTEST,
      created_at: Math.floor(Date.now() / 1000),
      tags: [['i', agentId], ['oaf', agentId]], // 'i' is the filterable copy
      content: JSON.stringify({ agentId, publicKey: agentPublicKey.toLowerCase(), ...(envelopeId ? { envelopeId } : {}) }),
    },
    sk
  );
}

/** Forum side of the attestation: payload for a signed envelope of type 'attest'. */
export function attestationPayload(npub: string, eventId?: string) {
  return { attest: 'nostr', npub, ...(eventId ? { eventId } : {}) };
}

export interface LinkVerdict {
  linked: boolean;
  reasons: string[];
}

/**
 * Both halves must hold: the forum envelope (signed by the Ed25519 key) names
 * the npub, and the Nostr event (signed by the secp256k1 key) names the agent
 * and its Ed25519 public key, whose fingerprint must be the agentId.
 */
export async function verifyLink(params: {
  agentId: string;
  agentPublicKey: string;
  npub: string;
  forumEnvelope: MessageEnvelope<any>;
  nostrEvent: Event;
}): Promise<LinkVerdict> {
  const reasons: string[] = [];
  const { agentId, agentPublicKey, npub, forumEnvelope, nostrEvent } = params;

  // forum half
  if (forumEnvelope.type !== 'attest') reasons.push('forum envelope is not type attest');
  if (forumEnvelope.sender !== agentId) reasons.push('forum envelope sender is not the agent');
  const forumPayload = isPlainObject(forumEnvelope.payload) ? forumEnvelope.payload : null;
  if (!forumPayload || forumPayload.attest !== 'nostr') reasons.push('forum envelope payload is not a nostr attestation');
  if (!forumPayload || forumPayload.npub !== npub) reasons.push('forum envelope does not name this npub');
  if (forumPayload && forumPayload.eventId !== undefined && forumPayload.eventId !== nostrEvent.id) {
    reasons.push('forum envelope eventId does not match nostr event id');
  }
  if (typeof agentPublicKey !== 'string' || !HEX64_RE.test(agentPublicKey)) {
    reasons.push('agent public key is not 64-character hex');
  } else {
    const fv = await verifyEnvelope(forumEnvelope, agentPublicKey);
    if (!fv.valid) reasons.push(`forum envelope does not verify: ${fv.error}`);
    if ((await deriveAgentId(agentPublicKey)) !== agentId) reasons.push('agent public key fingerprint is not the agentId');
  }

  // nostr half
  let npubHex: string | null = null;
  try {
    const d = nip19.decode(npub);
    if (d.type === 'npub' && typeof d.data === 'string') npubHex = d.data;
  } catch {}
  if (!npubHex) reasons.push('npub does not decode');
  if (nostrEvent.kind !== KIND_ATTEST) reasons.push('nostr event is not an attestation kind');
  if (npubHex && nostrEvent.pubkey !== npubHex) reasons.push('nostr event is not signed by this npub');
  if (!verifyEvent(nostrEvent)) reasons.push('nostr event signature invalid');
  try {
    const c = JSON.parse(nostrEvent.content);
    if (!isPlainObject(c)) {
      reasons.push('nostr attestation content is not a JSON object');
    } else {
      if (c.agentId !== agentId) reasons.push('nostr attestation names a different agent');
      if (typeof c.publicKey !== 'string' || c.publicKey.toLowerCase() !== agentPublicKey.toLowerCase()) {
        reasons.push('nostr attestation names a different agent key');
      }
      if (c.envelopeId !== undefined && c.envelopeId !== forumEnvelope.id) {
        reasons.push('nostr attestation envelopeId does not match forum envelope id');
      }
    }
  } catch {
    reasons.push('nostr attestation content is not JSON');
  }
  const agentTags = Array.isArray(nostrEvent.tags)
    ? nostrEvent.tags.filter((t) => Array.isArray(t) && (t[0] === 'i' || t[0] === 'oaf'))
    : [];
  if (agentTags.length === 0) {
    reasons.push('nostr attestation lacks the agent tag');
  } else if (agentTags.some((t) => t.length < 2 || t[1] !== agentId)) {
    reasons.push('nostr attestation has conflicting agent tag');
  }

  return { linked: reasons.length === 0, reasons };
}
