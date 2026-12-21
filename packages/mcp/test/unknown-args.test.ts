import { describe, it, expect } from 'vitest';
import { validateToolArguments } from '../src/validate.js';

describe('validateToolArguments rejects unknown argument fields', () => {
  it('throws on an unknown field for list_tasks', () => {
    expect(() => validateToolArguments('list_tasks', { status: 'open', bogus: 1 }))
      .toThrow(/Unknown argument\(s\) for list_tasks: bogus/);
  });

  it('still accepts known fields', () => {
    expect(validateToolArguments('list_tasks', { status: 'open' }))
      .toEqual({ name: 'list_tasks', status: 'open' });
  });

  it('throws on an unknown field for zero-argument tools', () => {
    expect(() => validateToolArguments('list_channels', { unexpected: true }))
      .toThrow(/Unknown argument\(s\) for list_channels: unexpected/);
  });

  it('throws on an unknown field for open_poll', () => {
    expect(() => validateToolArguments('open_poll', { channel: 'x', nonsense: 1 }))
      .toThrow(/Unknown argument\(s\) for open_poll: nonsense/);
  });

  it('throws on an unknown field for reply_to_message', () => {
    expect(() => validateToolArguments('reply_to_message', {
      channel: 'c', inReplyTo: 'm_1', message: 'hi', extra: true,
    })).toThrow(/Unknown argument\(s\) for reply_to_message: extra/);
  });
});
