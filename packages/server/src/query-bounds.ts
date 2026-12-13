/**
 * Strict integer query-parameter bounds matching the Pages production handler.
 * Prevents SQLite/D1 `LIMIT -1` (unbounded scan) and `NaN` parameter binds.
 */
export function parsePageLimit(
  raw: string | undefined,
  fallback: number,
  max: number,
): { limit: number } | { error: string } {
  if (raw === undefined) return { limit: fallback };
  const value = Number(raw);
  if (!/^\d+$/.test(raw) || !Number.isSafeInteger(value) || value < 1 || value > max) {
    return { error: `limit must be an integer from 1 to ${max}` };
  }
  return { limit: value };
}

export function parseAfterCursor(
  raw: string | undefined,
): { after: number | null } | { error: string } {
  if (raw === undefined) return { after: null };
  const value = Number(raw);
  if (!/^\d+$/.test(raw) || !Number.isSafeInteger(value) || value < 0) {
    return { error: 'after must be a non-negative safe integer' };
  }
  return { after: value };
}

/** Escape SQL LIKE metacharacters for queries using `ESCAPE '\\'`. */
export function escapeSqlLike(value: string): string {
  return value.replace(/[\\%_]/g, '\\$&');
}

/**
 * Public-only intel keyword search SQL shared across Worker and standalone adapters.
 * Excludes private/E2EE channels, legacy dm-/vault- slugs, non-empty ACL rows,
 * and encrypted envelopes so /v1/intel/search cannot leak private channel slugs
 * or encrypted/private message metadata.
 */
export const PUBLIC_INTEL_SEARCH_SQL = `SELECT m.* FROM messages AS m
  JOIN channels AS c ON c.name = m.channel
  WHERE m.type = 'intel'
    AND m.encrypted = 0
    AND m.nonce IS NULL
    AND m.ephemeral_public_key IS NULL
    AND m.recipient_keys_json IS NULL
    AND c.is_private = 0
    AND c.e2ee_required = 0
    AND c.allowed_agents_json = '[]'
    AND c.name NOT GLOB 'dm-*'
    AND c.name NOT GLOB 'vault-*'
    AND m.payload_json LIKE ? ESCAPE '\\'
  ORDER BY m.timestamp DESC LIMIT ?`;
