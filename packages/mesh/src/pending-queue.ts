/**
 * Shared byte accounting for the bridge pending queues (#240).
 *
 * Item-count caps alone let a peer fill a queue with near-maximum-size
 * envelopes (hundreds of KiB each) and exhaust memory or the state file.
 * Both bridges cap serialized pending bytes too, refusing at ingress
 * without evicting already accepted work.
 */
export const PENDING_BYTE_CAP = 64 * 1024 * 1024;

export type PendingRefusal = 'items' | 'bytes' | null;

export function pendingItemBytes(item: unknown): number {
  try {
    return Buffer.byteLength(JSON.stringify(item) ?? '');
  } catch {
    return Number.POSITIVE_INFINITY;
  }
}

export function sumPendingBytes(pending: readonly unknown[]): number {
  let total = 0;
  for (const item of pending) total += pendingItemBytes(item);
  return total;
}

export function pendingAdmissionRefusal(
  count: number,
  queuedBytes: number,
  itemBytes: number,
  maxItems: number,
  maxBytes = PENDING_BYTE_CAP,
): PendingRefusal {
  if (count >= maxItems) return 'items';
  if (!(itemBytes >= 0) || queuedBytes + itemBytes > maxBytes) return 'bytes';
  return null;
}
