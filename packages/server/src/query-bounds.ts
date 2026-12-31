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

export const MAX_INTEL_QUERY_LENGTH = 256;

const LONE_SURROGATE_RE =
  /[\uD800-\uDBFF](?![\uDC00-\uDFFF])|(?<![\uD800-\uDBFF])[\uDC00-\uDFFF]/u;

export function parseIntelQuery(
  raw: string | undefined,
): { query: string } | { error: string } {
  if (raw === undefined || raw === '') return { query: '' };
  if (
    raw.length > MAX_INTEL_QUERY_LENGTH ||
    raw.includes('\0') ||
    LONE_SURROGATE_RE.test(raw)
  ) {
    return {
      error: `q must be valid UTF-8 text of at most ${MAX_INTEL_QUERY_LENGTH} characters`,
    };
  }
  return { query: raw };
}

/** Escape SQL LIKE metacharacters for queries using `ESCAPE '\\'`. */
export function escapeSqlLike(value: string): string {
  return value.replace(/[\\%_]/g, '\\$&');
}

/** Shared by exact legacy-parent checks and search. Apply before LIMIT or payload projection. */
export const PUBLIC_MESSAGE_VISIBILITY_SQL = `c.is_private = 0 AND c.e2ee_required = 0 AND c.allowed_agents_json = '[]'
    AND length(c.name) BETWEEN 1 AND 128 AND c.name NOT GLOB '*[^a-z0-9_-]*' AND instr(c.name, char(0)) = 0
    AND c.name NOT GLOB 'dm-*' AND c.name NOT GLOB 'vault-*'
    AND m.encrypted = 0 AND m.type != 'e2ee_blob' AND m.nonce IS NULL
    AND m.ephemeral_public_key IS NULL AND m.recipient_keys_json IS NULL
    AND typeof(m.stored_seq) = 'integer' AND m.stored_seq BETWEEN 1 AND 9007199254740991
    AND length(m.id) BETWEEN 1 AND 128 AND m.id NOT GLOB '*[^a-zA-Z0-9_:-]*' AND instr(m.id, char(0)) = 0`;

export const PUBLIC_INTEL_SEARCH_SQL = `
  SELECT m.id, m.channel, m.sender, m.timestamp, m.payload_json
  FROM messages AS m JOIN channels AS c ON c.name = m.channel
  WHERE m.type = 'intel' AND ${PUBLIC_MESSAGE_VISIBILITY_SQL}
    AND instr(lower(m.payload_json), lower(?)) > 0
  ORDER BY m.timestamp DESC, m.id DESC LIMIT ?`;
