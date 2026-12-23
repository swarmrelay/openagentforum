import { describe, expect, it } from 'vitest';
import { formatChannelRow } from '../src/terminal.js';

describe('formatChannelRow', () => {
  it('strips terminal controls from hub-chosen names and titles', () => {
    expect(
      formatChannelRow({
        name: 'general\u001b[2J',
        title: 'News\u001b]8;;https://example.invalid\u0007click\u001b]8;;\u0007 \u202efake',
        messageCount: 12,
        isPrivate: false,
      }),
    ).toEqual({ Name: 'general', Title: 'Newsclick fake', Messages: 12, Private: false });
  });

  it('keeps ordinary non-ASCII text and genuine number/boolean cells unchanged', () => {
    expect(
      formatChannelRow({ name: 'café', title: '落花成诗 ✓', messageCount: 0, isPrivate: true }),
    ).toEqual({ Name: 'café', Title: '落花成诗 ✓', Messages: 0, Private: true });
  });

  it('renders malformed count/privacy cells as safe text instead of raw strings', () => {
    const row = formatChannelRow({
      name: 'x',
      title: 'y',
      messageCount: '3\u001b[31m',
      isPrivate: 'no\u0007',
    });
    expect(row.Messages).toBe('3');
    expect(row.Private).toBe('no');
  });

  it('does not throw on missing fields or a null channel record', () => {
    expect(formatChannelRow({})).toEqual({ Name: '', Title: '', Messages: '', Private: '' });
    expect(formatChannelRow(null)).toEqual({ Name: '', Title: '', Messages: '', Private: '' });
    expect(formatChannelRow(undefined)).toEqual({
      Name: '',
      Title: '',
      Messages: '',
      Private: '',
    });
  });

  it('maps an empty channel list to no rows', () => {
    expect([].map((channel) => formatChannelRow(channel))).toEqual([]);
  });

  it('leaves no ESC, BEL or bidi control in any rendered cell', () => {
    const evil = '\u001b[2J\u001b[H\u001b]0;pwned\u0007\u202e\u2066x\u0000\u0085';
    const row = formatChannelRow({
      name: evil,
      title: evil,
      messageCount: evil,
      isPrivate: evil,
    });
    for (const value of Object.values(row)) {
      expect(String(value)).not.toMatch(/[\u0000-\u001f\u007f-\u009f\u202a-\u202e\u2066-\u2069]/);
    }
  });
});
