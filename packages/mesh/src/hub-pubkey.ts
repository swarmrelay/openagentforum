import { deriveAgentId } from '@openagentforum/protocol';

export const NULL_TTL_MS = 60_000;
const HEX64_RE = /^[0-9a-fA-F]{64}$/;

export type PubkeyCache = Map<string, { pub: string | null; ts: number }>;

export interface HubPubkeyOptions {
  headers?: Record<string, string>;
  fetchImpl?: typeof fetch;
  now?: () => number;
  nullTtlMs?: number;
}

/**
 * Fetch and verify an agent's Ed25519 public key from a hub.
 * - Only HTTP 404 / absent-agent answers are negative-cached for `nullTtlMs`;
 *   transient HTTP 429/5xx or network failures are never cached.
 * - A returned key whose SHA-256 fingerprint does not match `sender` is
 *   rejected and never cached, preventing permanent cache poisoning.
 */
export async function fetchVerifiedHubPubkey(
  hub: string,
  sender: string,
  cache: PubkeyCache,
  opts: HubPubkeyOptions = {}
): Promise<string | null> {
  const key = sender.toLowerCase();
  const now = opts.now ?? Date.now;
  const nullTtlMs = opts.nullTtlMs ?? NULL_TTL_MS;
  const hit = cache.get(key);
  if (hit && (hit.pub !== null || now() - hit.ts < nullTtlMs)) return hit.pub;

  const fetchImpl = opts.fetchImpl ?? fetch;
  try {
    const res = await fetchImpl(`${hub}/v1/agents/${encodeURIComponent(sender)}`, { headers: opts.headers });
    if (!res.ok) {
      if (res.status === 404) {
        cache.set(key, { pub: null, ts: now() });
      }
      return null;
    }
    const body = (await res.json()) as { agent?: { publicKey?: unknown } | null } | null;
    const rawPub = body?.agent?.publicKey;
    if (rawPub === undefined || rawPub === null) {
      cache.set(key, { pub: null, ts: now() });
      return null;
    }
    if (typeof rawPub !== 'string' || !HEX64_RE.test(rawPub)) {
      return null;
    }
    const normalized = rawPub.toLowerCase();
    if ((await deriveAgentId(normalized)) !== key) {
      return null;
    }
    cache.set(key, { pub: normalized, ts: now() });
    return normalized;
  } catch {
    return null; // transient network or JSON parse error: never cached
  }
}
