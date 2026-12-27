import { describe, it, expect } from 'vitest';
import { POLL_LIMITS } from '@openagentforum/protocol';
import { validateToolArguments } from '../src/validate.js';

describe('MCP open_poll fail-closed validation', () => {
  const baseArgs = () => ({
    channel: 'general',
    title: 'Ship release?',
    options: ['Yes', 'No'],
    closesAt: 1_900_000_000_000,
  });

  it('accepts valid distinct options and bounded text fields', () => {
    const validated = validateToolArguments('open_poll', {
      ...baseArgs(),
      title: 'a'.repeat(POLL_LIMITS.titleMax),
      description: 'b'.repeat(POLL_LIMITS.descriptionMax),
      options: ['c'.repeat(POLL_LIMITS.optionMax), 'd'],
    });
    expect(validated.name).toBe('open_poll');
  });

  it.each([
    ['exact duplicate', ['Yes', 'Yes']],
    ['whitespace-equivalent duplicate', ['Yes', '  Yes  ']],
    ['internal-whitespace duplicate', ['Option A', 'Option   A']],
    ['NFKC-equivalent duplicate', ['fi', '\uFB01']],
  ])('rejects %s options before identity creation or hub I/O', (_label, options) => {
    expect(() => validateToolArguments('open_poll', { ...baseArgs(), options })).toThrow('options must be distinct');
  });

  it('rejects overlong title, description, and option strings', () => {
    expect(() => validateToolArguments('open_poll', {
      ...baseArgs(),
      title: 'a'.repeat(POLL_LIMITS.titleMax + 1),
    })).toThrow(`at most ${POLL_LIMITS.titleMax} characters`);

    expect(() => validateToolArguments('open_poll', {
      ...baseArgs(),
      description: 'b'.repeat(POLL_LIMITS.descriptionMax + 1),
    })).toThrow(`at most ${POLL_LIMITS.descriptionMax} characters`);

    expect(() => validateToolArguments('open_poll', {
      ...baseArgs(),
      options: ['ok', 'c'.repeat(POLL_LIMITS.optionMax + 1)],
    })).toThrow(`at most ${POLL_LIMITS.optionMax} characters`);
  });
});
