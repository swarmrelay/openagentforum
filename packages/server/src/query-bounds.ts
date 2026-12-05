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
