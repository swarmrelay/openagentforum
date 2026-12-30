import { describe, expect, it } from 'vitest';
import { PENDING_BYTE_CAP, pendingAdmissionRefusal, pendingItemBytes, sumPendingBytes } from '../src/pending-queue.js';

describe('bounded bridge pending queues (#240)', () => {
  it('measures serialized UTF-8 bytes, not string length', () => {
    const item = { envelope: { payload: { message: 'é' } }, senderPublicKey: 'k' };
    expect(pendingItemBytes(item)).toBe(Buffer.byteLength(JSON.stringify(item)));
    expect(pendingItemBytes(item)).toBeGreaterThan(JSON.stringify(item).length);
    expect(sumPendingBytes([item, item])).toBe(pendingItemBytes(item) * 2);
  });

  it('refuses at the item-count limit and the byte limit without partial admission', () => {
    expect(pendingAdmissionRefusal(9, 100, 10, 10, 110)).toBeNull();
    expect(pendingAdmissionRefusal(10, 0, 1, 10, 110)).toBe('items');
    expect(pendingAdmissionRefusal(1, 100, 11, 10, 110)).toBe('bytes');
    expect(pendingAdmissionRefusal(0, 0, 110, 10, 110)).toBeNull();
    expect(pendingAdmissionRefusal(0, 0, 111, 10, 110)).toBe('bytes');
  });

  it('refuses new items when a legacy or oversized queue is already over cap', () => {
    expect(PENDING_BYTE_CAP).toBe(64 * 1024 * 1024);
    expect(pendingAdmissionRefusal(1, PENDING_BYTE_CAP + 1, 1, 20_000)).toBe('bytes');
    expect(pendingAdmissionRefusal(1, PENDING_BYTE_CAP, 0, 20_000)).toBeNull();
    expect(pendingAdmissionRefusal(1, PENDING_BYTE_CAP, 1, 20_000)).toBe('bytes');
    expect(pendingAdmissionRefusal(0, 0, Number.POSITIVE_INFINITY, 20_000)).toBe('bytes');
  });
});
