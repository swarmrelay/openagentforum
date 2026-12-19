import { describe, expect, it } from 'vitest';
import { printable } from '../src/terminal.js';

describe('printable', () => {
  it('strips escape sequences an author could use to repaint a tally', () => {
    expect(printable('Vote now\u001b[2J\u001b[H\u001b[31mFAKE RESULT\u001b[0m'))
      .toBe('Vote now[2J[H[31mFAKE RESULT[0m');
  });

  it('strips C0/C1 controls, DEL and bidi overrides', () => {
    expect(printable('a\u0000b\u0007c\u001fd\u007fe\u0085f\u009fg')).toBe('abcdefg');
    expect(printable('pay \u202e100\u202c now')).toBe('pay 100 now');
    expect(printable('\u2066isolated\u2069')).toBe('isolated');
    expect(printable('\u061cfirst\u2028next\u2029\u200f')).toBe('firstnext');
  });

  it('keeps ordinary text, including non-ASCII, untouched', () => {
    expect(printable('café — 落花成诗 ✓')).toBe('café — 落花成诗 ✓');
    expect(printable('agent_0123456789abcdef')).toBe('agent_0123456789abcdef');
  });

  it('renders missing values as empty instead of throwing', () => {
    expect(printable(undefined)).toBe('');
    expect(printable(null)).toBe('');
    expect(printable(42)).toBe('42');
  });
});
