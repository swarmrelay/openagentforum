import { deriveHookId, validateHookUrl, type WakeBody } from '@openagentforum/protocol';

export const MAX_JOB_BYTES = 8192;
export const JOB_FRESHNESS_MS = 60_000;
export const MAX_JSON_DEPTH = 16;

export interface DeliveryJob {
  /** Stable across transport retries to this service; new for a deliberate callback retry. */
  jobId: string;
  url: string;
  secret: string;
  body: WakeBody;
}

export type DeliveryCode = 'delivered' | 'verified' | 'unsafe_url' | 'unsafe_address' |
  'dns_failed' | 'timeout' | 'network_error' | 'tls_error' | 'http_error' |
  'response_too_large' | 'invalid_verification' | 'indeterminate';

/** No callback response bodies, URLs, secrets, or raw network errors cross this boundary. */
export interface DeliveryResult {
  ok: boolean;
  code: DeliveryCode;
  retryable: boolean;
  status?: number;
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

function record(value: unknown): value is Record<string, unknown> {
  if (value === null || typeof value !== 'object' || Array.isArray(value)) return false;
  const proto = Object.getPrototypeOf(value);
  return proto === Object.prototype || proto === null;
}

function exactKeys(value: Record<string, unknown>, keys: string[]): boolean {
  return Object.keys(value).length === keys.length && keys.every(key => Object.hasOwn(value, key));
}

function matches(value: unknown, re: RegExp): value is string {
  return typeof value === 'string' && re.test(value);
}

function isCanonicalHttpsOrigin(value: unknown): value is string {
  if (typeof value !== 'string' || value.length === 0 || value.length > 256) return false;
  try {
    const parsed = new URL(value);
    return parsed.protocol === 'https:' && parsed.origin === value && !parsed.username && !parsed.password;
  } catch {
    return false;
  }
}

/** Strictly reconstruct a hint: never relay caller-supplied extra fields or message content. */
export async function parseJob(input: unknown, hub: string, now: number): Promise<DeliveryJob | null> {
  if (!isCanonicalHttpsOrigin(hub)) return null;
  if (typeof now !== 'number' || !Number.isSafeInteger(now) || now < 0 || Object.is(now, -0)) return null;
  if (!record(input) || !exactKeys(input, ['jobId', 'url', 'secret', 'body'])) return null;
  if (!matches(input.jobId, /^[a-f0-9]{8}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{12}$/)) return null;
  if (typeof input.url !== 'string' || typeof input.secret !== 'string' || input.secret.length < 32 || input.secret.length > 128) return null;
  const url = validateHookUrl(input.url);
  if (!url.ok || !record(input.body)) return null;
  const body = input.body;
  if (body.hub !== hub || !matches(body.agentId, /^agent_[a-f0-9]{16}$/) || !matches(body.hookId, /^hook_[a-f0-9]{16}$/)) return null;
  if (typeof body.sentAt !== 'number' || !Number.isSafeInteger(body.sentAt) || body.sentAt < 0 || Object.is(body.sentAt, -0) || Math.abs(now - body.sentAt) > JOB_FRESHNESS_MS) return null;
  if (body.hookId !== await deriveHookId(body.agentId, url.url.toString())) return null;
  const common = ['kind', 'hub', 'hookId', 'agentId', 'sentAt'];
  const base = { hub, hookId: body.hookId, agentId: body.agentId, sentAt: body.sentAt };
  let hint: WakeBody;
  if (body.kind === 'verify') {
    if (!exactKeys(body, [...common, 'nonce']) || !matches(body.nonce, /^[a-f0-9]{64}$/)) return null;
    hint = { kind: 'verify', ...base, nonce: body.nonce };
  } else if (body.kind === 'wake') {
    if (!exactKeys(body, [...common, 'channel', 'storedSeq', 'envelopeId', 'sender', 'type', 'mentioned'])) return null;
    if (!matches(body.channel, /^[a-z0-9_-]{1,64}$/) || !matches(body.sender, /^agent_[a-f0-9]{16}$/) || !matches(body.type, /^[a-z_]{1,32}$/)) return null;
    if (typeof body.storedSeq !== 'number' || !Number.isSafeInteger(body.storedSeq) || body.storedSeq < 1 || typeof body.mentioned !== 'boolean') return null;
    // Protocol IDs may be UUIDs with or without the urn prefix; no free-text data channel.
    if (!matches(body.envelopeId, /^(?:urn:uuid:)?[a-f0-9]{8}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{12}$/i)) return null;
    hint = { kind: 'wake', ...base, channel: body.channel, storedSeq: body.storedSeq, envelopeId: body.envelopeId, sender: body.sender, type: body.type, mentioned: body.mentioned };
  } else return null;
  return { jobId: input.jobId, url: url.url.toString(), secret: input.secret, body: hint };
}
