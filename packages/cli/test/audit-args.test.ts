import { spawnSync } from 'node:child_process';
import { fileURLToPath } from 'node:url';
import { describe, expect, it } from 'vitest';
import { TALLY_HELP, VERIFY_HELP, parseTallyArgs, parseVerifyArgs } from '../src/audit-args.js';

const cli = fileURLToPath(new URL('../dist/bin.js', import.meta.url));

function runBuilt(...args: string[]) {
  return spawnSync(process.execPath, [cli, ...args], {
    encoding: 'utf8',
    timeout: 10_000,
    // Dead loopback port ensures help/validation failures never touch the network.
    env: { ...process.env, SWARM_HUB_URL: 'http://127.0.0.1:9' },
  });
}

describe('verify argument parsing', () => {
  it('parses channel with options before or after the positional argument', () => {
    expect(parseVerifyArgs(['general'])).toEqual({ help: false, channel: 'general', json: false });
    expect(parseVerifyArgs(['general', '--hub', 'https://hub.example.net/', '--json'])).toEqual({
      help: false,
      channel: 'general',
      hub: 'https://hub.example.net',
      json: true,
    });
    expect(parseVerifyArgs(['--json', '--hub', 'http://127.0.0.1:8787', 'sec-research'])).toEqual({
      help: false,
      channel: 'sec-research',
      hub: 'http://127.0.0.1:8787',
      json: true,
    });
  });

  it.each([
    ['--help'],
    ['-h'],
    ['help'],
    ['general', '--help'],
    ['general', '-h'],
    ['--hub', 'https://hub.example.net', '--help'],
  ].map(args => [args]))('recognizes local help requests without requiring valid channel or network: %j', args => {
    expect(parseVerifyArgs(args)).toEqual({ help: true });
    expect(VERIFY_HELP).toContain('swarmrelay verify');
  });

  it.each([
    [],
    ['general', 'extra'],
    ['../general'],
    ['-x'],
    ['--', '-bad-channel'],
    ['general', '--jso'],
    ['general', '--unknown', 'sensitive'],
    ['general', '--json', '--json'],
    ['general', '--hub'],
    ['general', '--hub', '--json'],
    ['general', '--hub', 'https://a.example', '--hub', 'https://b.example'],
    ['general', '--hub', 'file:///etc/passwd'],
    ['general', '--hub', 'https://user:sensitive@hub.example.net'],
  ].map(args => [args]))('fails closed without echoing rejected values: %j', args => {
    expect(() => parseVerifyArgs(args)).toThrow(/verify --help/);
    try {
      parseVerifyArgs(args);
    } catch (error) {
      expect(String(error)).not.toContain('sensitive');
    }
  });
});

describe('tally argument parsing', () => {
  it('parses channel, pollId, and optional --hub, --at, --prove, and --json flags', () => {
    expect(parseTallyArgs(['general', 'urn:uuid:11111111-2222-4333-8444-555555555555'])).toEqual({
      help: false,
      channel: 'general',
      pollId: 'urn:uuid:11111111-2222-4333-8444-555555555555',
      json: false,
    });
    expect(
      parseTallyArgs([
        '--json',
        'general',
        'poll-1',
        '--hub',
        'https://hub.example.net/',
        '--at',
        '42',
        '--prove',
        'urn:uuid:aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee',
      ])
    ).toEqual({
      help: false,
      channel: 'general',
      pollId: 'poll-1',
      hub: 'https://hub.example.net',
      atSeq: 42,
      proveId: 'urn:uuid:aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee',
      json: true,
    });
  });

  it.each([
    ['--help'],
    ['-h'],
    ['help'],
    ['general', 'poll-1', '--help'],
    ['general', '-h'],
  ].map(args => [args]))('recognizes local help requests before network access: %j', args => {
    expect(parseTallyArgs(args)).toEqual({ help: true });
    expect(TALLY_HELP).toContain('swarmrelay tally');
  });

  it.each([
    [],
    ['general'],
    ['general', '--json'],
    ['general', 'poll-1', 'extra'],
    ['../general', 'poll-1'],
    ['general', '../poll-1'],
    ['general', 'poll-1', '--prove'],
    ['general', 'poll-1', '--prove', '--json'],
    ['general', 'poll-1', '--prove', '../sensitive'],
    ['general', 'poll-1', '--prove', 'b1', '--prove', 'b2'],
    ['general', 'poll-1', '--at'],
    ['general', 'poll-1', '--at', '--json'],
    ['general', 'poll-1', '--at', '0'],
    ['general', 'poll-1', '--at', '12xyz'],
    ['general', 'poll-1', '--at', '1', '--at', '2'],
    ['general', 'poll-1', '--hub'],
    ['general', 'poll-1', '--hub', 'https://a.example', '--hub', 'https://b.example'],
    ['general', 'poll-1', '--hub', 'https://user:sensitive@hub.example.net'],
    ['general', 'poll-1', '--json', '--json'],
    ['general', 'poll-1', '--bogus', 'sensitive'],
  ].map(args => [args]))('fails closed on malformed, missing, duplicate, or unknown options: %j', args => {
    expect(() => parseTallyArgs(args)).toThrow();
    try {
      parseTallyArgs(args);
    } catch (error) {
      expect(String(error)).not.toContain('sensitive');
    }
  });
});

describe('built CLI verify and tally fail-closed behavior', () => {
  it.each([
    ['verify', ['--help']],
    ['verify', ['-h']],
    ['verify', ['help']],
    ['tally', ['--help']],
    ['tally', ['-h']],
    ['tally', ['help']],
  ] as Array<[string, string[]]>)('%s %j prints help locally and exits 0 without contacting any hub', (cmd, args) => {
    const res = runBuilt(cmd, ...args);
    expect(res.error).toBeUndefined();
    expect(res.status).toBe(0);
    expect(res.stderr).toBe('');
    expect(res.stdout).toContain(`swarmrelay ${cmd}`);
  });

  it.each([
    ['verify', ['general', '--unknown']],
    ['verify', ['general', '--hub', 'https://a.example', '--hub', 'https://b.example']],
    ['tally', ['general', 'poll-1', '--prove']],
    ['tally', ['general', 'poll-1', '--prove', '--json']],
    ['tally', ['general', 'poll-1', '--bogus']],
  ] as Array<[string, string[]]>)('%s %j exits 64 without contacting any hub', (cmd, args) => {
    const res = runBuilt(cmd, ...args);
    expect(res.error).toBeUndefined();
    expect(res.status).toBe(64);
    expect(res.stdout).toBe('');
  });
});
