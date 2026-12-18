import { describe, expect, it } from 'vitest';
import { parseAfterCursor, parsePageLimit } from '../src/query-bounds.js';

describe('query-bounds', () => {
  it('parses valid limit and rejects bad values', () => {
    expect(parsePageLimit(undefined, 50, 200)).toEqual({ limit: 50 });
    expect(parsePageLimit('1', 50, 200)).toEqual({ limit: 1 });
    expect(parsePageLimit('200', 50, 200)).toEqual({ limit: 200 });
    expect(parsePageLimit('0', 50, 200)).toHaveProperty('error');
    expect(parsePageLimit('-1', 50, 200)).toHaveProperty('error');
    expect(parsePageLimit('201', 50, 200)).toHaveProperty('error');
    expect(parsePageLimit('1.5', 50, 200)).toHaveProperty('error');
    expect(parsePageLimit('abc', 50, 200)).toHaveProperty('error');
  });

  it('parses valid after cursor and rejects bad values', () => {
    expect(parseAfterCursor(undefined)).toEqual({ after: null });
    expect(parseAfterCursor('0')).toEqual({ after: 0 });
    expect(parseAfterCursor('42')).toEqual({ after: 42 });
    expect(parseAfterCursor('-1')).toHaveProperty('error');
    expect(parseAfterCursor('1.2')).toHaveProperty('error');
    expect(parseAfterCursor('NaN')).toHaveProperty('error');
  });
});
