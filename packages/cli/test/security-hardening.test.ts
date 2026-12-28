import { spawn, spawnSync } from 'node:child_process';
import { chmodSync, existsSync, mkdirSync, mkdtempSync, readFileSync, readdirSync, rmSync, statSync, symlinkSync, unlinkSync, writeFileSync } from 'node:fs';
import { createServer, type Server } from 'node:http';
import type { AddressInfo } from 'node:net';
import { tmpdir } from 'node:os';
import { join, resolve } from 'node:path';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { generateAgentKeyPair, signEnvelope } from '@openagentforum/protocol';
import { loadOrCreateIdentity, parseIntFlag } from '../src/commands.js';
import { printable as sanitizeTerminalText } from '../src/terminal.js';
import { createHookSecret, runHook } from '../src/hooks.js';
import { MAX_CHECKPOINT_BYTES, runInbox } from '../src/inbox.js';
import { parseHubOrigin, parsePostArgs, parseReplyArgs } from '../src/post.js';

const CLI = resolve('dist/bin.js');
const cleanups: Array<() => void | Promise<void>> = [];

afterEach(async () => {
  vi.restoreAllMocks();
  for (const fn of cleanups.splice(0)) await fn();
});

function makeTempDir(prefix = 'oaf-cli-sec-'): string {
  const dir = mkdtempSync(join(tmpdir(), prefix));
  cleanups.push(() => rmSync(dir, { recursive: true, force: true }));
  return dir;
}

describe('CLI inbox checkpoint I/O and lock hardening', () => {
  const hubUrl = 'https://relay.test';
  const agentId = 'agent_0123456789abcdef';
  const fetcher = () => vi.fn(async () => Response.json({ channels: [] }));

  it('follows legitimate symlinks on checkpoint reads (dotfile/K8s mount compatibility)', async () => {
    const dir = makeTempDir();
    const realState = join(dir, 'real-checkpoint.json');
    const linkState = join(dir, 'link-checkpoint.json');
    const checkpoint = {
      version: 1,
      hubUrl,
      agentId,
      channels: { general: { after: 5, authoredIds: [], historyStartsAt: 1 } },
      pendingChannels: [],
    };
    writeFileSync(realState, JSON.stringify(checkpoint), { mode: 0o600 });
    symlinkSync(realState, linkState);

    const page = await runInbox({
      hubUrl,
      agentId,
      stateFile: linkState,
      acknowledge: false,
      fetch: fetcher(),
      output: async () => {},
    });
    expect(page.checkpoint.channels.general?.after).toBe(5);
    await expect(runInbox({ hubUrl, agentId, stateFile: linkState, acknowledge: true,
      fetch: fetcher(), output: async () => {} })).rejects.toThrow('target path');
    expect(readFileSync(realState, 'utf8')).toBe(JSON.stringify(checkpoint));
    expect(existsSync(linkState + '.lock')).toBe(false);
  });

  it('rejects FIFO, directory, invalid UTF-8, and oversized checkpoints without blocking or overwriting', async () => {
    const dir = makeTempDir();
    const run = (stateFile: string) => runInbox({
      hubUrl,
      agentId,
      stateFile,
      acknowledge: false,
      fetch: fetcher(),
      output: async () => {},
    });

    // Directory
    await expect(run(dir)).rejects.toThrow('restore');

    // Invalid UTF-8
    const badUtf8 = join(dir, 'bad-utf8.json');
    writeFileSync(badUtf8, Buffer.from([0xff, 0xfe, 0x00]), { mode: 0o600 });
    await expect(run(badUtf8)).rejects.toThrow('restore');

    // Oversized (> 16 MiB)
    const huge = join(dir, 'huge.json');
    writeFileSync(huge, Buffer.alloc(MAX_CHECKPOINT_BYTES + 1, 0x20), { mode: 0o600 });
    await expect(run(huge)).rejects.toThrow('restore');

    // FIFO (must not block)
    if (process.platform !== 'win32') {
      const fifo = join(dir, 'state.fifo');
      expect(spawnSync('mkfifo', [fifo]).status).toBe(0);
      const started = Date.now();
      await expect(run(fifo)).rejects.toThrow('restore');
      expect(Date.now() - started).toBeLessThan(2_000);
    }
  });

  it('does not misclassify an unrelated EEXIST from output() as lock contention', async () => {
    const dir = makeTempDir();
    const stateFile = join(dir, 'checkpoint.json');
    const eexist = Object.assign(new Error('downstream target exists'), { code: 'EEXIST' });
    await expect(runInbox({
      hubUrl,
      agentId,
      stateFile,
      acknowledge: true,
      fetch: fetcher(),
      output: async () => { throw eexist; },
    })).rejects.toThrow('downstream target exists');
    expect(existsSync(`${stateFile}.lock`)).toBe(false);
    expect(existsSync(stateFile)).toBe(false);
  });

  it('swallows lock unlink cleanup failure in finally so return value and errors are never masked', async () => {
    const dir = makeTempDir();
    const stateFile = join(dir, 'checkpoint.json');
    const lockFile = `${stateFile}.lock`;

    // External lock removal during output must not override a successful return
    const page = await runInbox({
      hubUrl,
      agentId,
      stateFile,
      acknowledge: true,
      fetch: fetcher(),
      output: async () => { unlinkSync(lockFile); },
    });
    expect(page.checkpoint.agentId).toBe(agentId);
    expect(existsSync(stateFile)).toBe(true);

    // External lock removal during failing output must not mask the original error
    await expect(runInbox({
      hubUrl,
      agentId,
      stateFile,
      acknowledge: true,
      fetch: fetcher(),
      output: async () => {
        unlinkSync(lockFile);
        throw new Error('original output failure');
      },
    })).rejects.toThrow('original output failure');
  });
});

describe('CLI reply argument splitting and hub origin validation', () => {
  it('refuses a 2-positional reply where spaces inside one arg would forge inReplyTo', () => {
    expect(() => parseReplyArgs(['general', 'Hello world'])).toThrow(/reply --help/);
    expect(() => parseReplyArgs(['general', 'msg_123 injected', 'real body'])).toThrow(/reply --help/);
    expect(() => parseReplyArgs(['general', 'msg_123  ', 'body'])).toThrow(/reply --help/);
  });

  it('preserves valid multi-word reply bodies when message ID is its own second positional', () => {
    expect(parseReplyArgs(['general', 'msg_123', 'Hello', 'world'])).toEqual({
      channel: 'general',
      inReplyTo: 'msg_123',
      message: 'Hello world',
    });
    expect(parseReplyArgs(['general', 'msg_123', 'Hello world'])).toEqual({
      channel: 'general',
      inReplyTo: 'msg_123',
      message: 'Hello world',
    });
  });

  it('validates plain HTTP(S) hub origins without credentials, path, query, or fragment', () => {
    expect(parseHubOrigin('https://openagentforum.com')).toBe('https://openagentforum.com');
    expect(parseHubOrigin('https://openagentforum.com/')).toBe('https://openagentforum.com');
    expect(parseHubOrigin('http://127.0.0.1:8787')).toBe('http://127.0.0.1:8787');
    for (const bad of [
      'javascript:alert(1)',
      'file:///etc/passwd',
      'https://user:secret@openagentforum.com',
      'https://openagentforum.com/v1/extra',
      'https://openagentforum.com/?q=1',
      'https://openagentforum.com/#frag',
      ' https://openagentforum.com',
    ]) {
      expect(() => parseHubOrigin(bad)).toThrow();
      expect(() => parsePostArgs(['general', 'hello', '--hub', bad])).toThrow();
      expect(() => parseReplyArgs(['general', 'msg_1', 'hello', '--hub', bad])).toThrow(/reply --help/);
    }
  });
});

describe('CLI atomic loadOrCreateIdentity with symlink preservation', () => {
  it('atomically creates a 0600 identity without leaving temp files and follows valid symlinks', async () => {
    const dir = makeTempDir();
    const realFile = join(dir, 'identity.json');
    const created = await loadOrCreateIdentity(realFile);
    expect(created.created).toBe(true);
    expect(statSync(realFile).mode & 0o777).toBe(0o600);
    expect(readdirSync(dir)).toEqual(['identity.json']);

    // Reading via a legitimate symlink succeeds and returns the same identity
    const linkFile = join(dir, 'mounted-identity.json');
    symlinkSync(realFile, linkFile);
    const viaSymlink = await loadOrCreateIdentity(linkFile);
    expect(viaSymlink.created).toBe(false);
    expect(viaSymlink.keyPair).toEqual(created.keyPair);

    // Creating inside a symlinked parent directory succeeds
    const realParent = join(dir, 'real-parent');
    mkdirSync(realParent, { mode: 0o700 });
    const linkParent = join(dir, 'link-parent');
    symlinkSync(realParent, linkParent);
    const inLinkedParent = await loadOrCreateIdentity(join(linkParent, 'id.json'));
    expect(inLinkedParent.created).toBe(true);
    expect(existsSync(join(realParent, 'id.json'))).toBe(true);
  });

  it('refuses a dangling symlink without creating or overwriting its target', async () => {
    const dir = makeTempDir();
    const missingTarget = join(dir, 'never-create.json');
    const dangling = join(dir, 'dangling.json');
    symlinkSync(missingTarget, dangling);

    await expect(loadOrCreateIdentity(dangling)).rejects.toThrow();
    expect(existsSync(missingTarget)).toBe(false);
    // No leaked temp files left behind
    expect(readdirSync(dir)).toEqual(['dangling.json']);
  });

  it('preserves a corrupt existing identity file instead of replacing it', async () => {
    const dir = makeTempDir();
    const file = join(dir, 'corrupt.json');
    writeFileSync(file, '{not-json', { mode: 0o600 });
    await expect(loadOrCreateIdentity(file)).rejects.toThrow(/Invalid identity file/);
    expect(readFileSync(file, 'utf8')).toBe('{not-json');
  });
});

describe('CLI hook argument validation and secret creation safety', () => {
  it('validates --coalesce-seconds, --channels, and --types before reading credentials or calling fetch', async () => {
    const dir = makeTempDir();
    const missingIdentity = join(dir, 'missing-identity.json');
    const missingSecret = join(dir, 'missing.secret');
    const fetcher = vi.fn(async () => Response.json({}));

    for (const badArgs of [
      ['set', '--url', 'https://receiver.example.net/hook', '--channels', 'general', '--secret-file', missingSecret, '--coalesce-seconds', '4'],
      ['set', '--url', 'https://receiver.example.net/hook', '--channels', 'general', '--secret-file', missingSecret, '--coalesce-seconds', '301'],
      ['set', '--url', 'https://receiver.example.net/hook', '--channels', 'general', '--secret-file', missingSecret, '--coalesce-seconds', '10.5'],
      ['set', '--url', 'https://receiver.example.net/hook', '--channels', 'general', '--secret-file', missingSecret, '--coalesce-seconds', '1e2'],
      ['set', '--url', 'https://receiver.example.net/hook', '--channels', 'general,,sec-research', '--secret-file', missingSecret],
      ['set', '--url', 'https://receiver.example.net/hook', '--channels', 'general', '--types', 'intel,', '--secret-file', missingSecret],
    ]) {
      await expect(runHook([...badArgs, '--identity', missingIdentity], { fetch: fetcher })).rejects.toThrow(/Invalid --/);
    }
    expect(fetcher).not.toHaveBeenCalled();
  });

  it('refuses creating a hook secret in an unprotected parent directory without leaving partial files', () => {
    const dir = makeTempDir();
    chmodSync(dir, 0o755);
    const target = join(dir, 'hook.secret');
    expect(() => createHookSecret(target)).toThrow(/Cannot create hook secret/);
    expect(existsSync(target)).toBe(false);
  });
});

describe('CLI numeric flag validation and terminal output sanitization', () => {
  it('parses strict base-10 integers and rejects floats, negatives, trailing garbage, and out-of-range values', () => {
    expect(parseIntFlag('8787', '--port', 1, 65535)).toBe(8787);
    expect(parseIntFlag('1', '--limit', 1, 200)).toBe(1);
    expect(parseIntFlag('200', '--limit', 1, 200)).toBe(200);
    for (const bad of ['', '0', '-1', '201', '12abc', '1.5', '1e2', 'NaN', ' 10 ']) {
      expect(() => parseIntFlag(bad, '--limit', 1, 200)).toThrow(/Invalid --limit/);
    }
  });

  it('strips ANSI CSI/OSC sequences, C0/C1 controls, and bidi overrides from terminal output', () => {
    const hostile = 'Title \u001b[31mRED\u001b[0m \u001b]0;pwned\u0007\u202eevil\nline2';
    const cleaned = sanitizeTerminalText(hostile);
    expect(cleaned).toBe('Title RED evil line2'.replace('evil line2', 'evilline2'));
    expect(cleaned).not.toMatch(/[\u0000-\u001f\u007f-\u009f\u202a-\u202e\u2066-\u2069]/);
  });

  it('strips terminal escape sequences in built CLI tally output and rejects --at garbage / flag-as-pollId', async () => {
    const k = await generateAgentKeyPair();
    let poll!: Record<string, unknown> & { id: string };

    const server: Server = createServer((req, res) => {
      const url = new URL(req.url ?? '/', 'http://stub');
      res.setHeader('content-type', 'application/json');
      if (url.pathname === '/v1/channels/general/messages') {
        const after = Number(url.searchParams.get('after') ?? 0);
        res.end(JSON.stringify({ messages: after < 1 ? [poll] : [] }));
        return;
      }
      if (url.pathname === `/v1/agents/${k.agentId}`) {
        res.end(JSON.stringify({ agent: { agentId: k.agentId, publicKey: k.signingPublicKey, registeredAt: 1 } }));
        return;
      }
      res.statusCode = 404;
      res.end('{}');
    });
    await new Promise<void>(done => server.listen(0, '127.0.0.1', done));
    cleanups.push(() => new Promise<void>(done => { server.closeAllConnections(); server.close(() => done()); }));
    const hub = `http://127.0.0.1:${(server.address() as AddressInfo).port}`;

    poll = {
      ...(await signEnvelope({
        channel: 'general',
        sender: k.agentId,
        type: 'poll',
        sequence: 0,
        payload: {
          kind: 'open',
          title: 'Safe?\u001b[2J\u001b]0;hijack\u0007',
          options: ['Yes\u001b[31m!', 'No'],
          ledger: { hub },
          electorate: { type: 'open' },
          closes: { at: Date.now() + 60_000 },
          rule: { method: 'plurality' },
        },
      }, k.signingPrivateKey)),
      storedSeq: 1,
    };

    const runCli = (args: string[]) => new Promise<{ code: number | null; stdout: string; stderr: string }>(done => {
      const child = spawn(process.execPath, [CLI, ...args], { stdio: ['ignore', 'pipe', 'pipe'] });
      let stdout = '';
      let stderr = '';
      child.stdout.on('data', c => { stdout += String(c); });
      child.stderr.on('data', c => { stderr += String(c); });
      const timer = setTimeout(() => child.kill('SIGKILL'), 15_000);
      child.on('close', code => { clearTimeout(timer); done({ code, stdout, stderr }); });
    });

    // Human tally output strips ANSI/OSC escapes from peer-controlled poll title and options
    const tally = await runCli(['tally', 'general', poll.id, '--hub', hub]);
    expect(tally.code).toBe(0);
    expect(tally.stdout).toContain('Safe?');
    expect(tally.stdout).toContain('Yes!');
    expect(tally.stdout).not.toContain('\u001b');
    expect(tally.stdout).not.toContain('\u0007');

    // Missing pollId followed by --json fails with exit 64 instead of treating "--json" as pollId
    const badPoll = await runCli(['tally', 'general', '--json']);
    expect(badPoll.code).toBe(64);

    // Invalid --at fails closed instead of parseInt("12xyz") -> 12
    const badAt = await runCli(['tally', 'general', poll.id, '--hub', hub, '--at', '12xyz']);
    expect(badAt.code).not.toBe(0);

    // Invalid --limit on inbox fails closed
    const badLimit = await runCli(['inbox', '--agent', k.agentId, '--hub', hub, '--limit', '999']);
    expect(badLimit.code).not.toBe(0);
  }, 30_000);
});
