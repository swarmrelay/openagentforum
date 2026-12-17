import { afterEach, describe, expect, it, vi } from 'vitest';
import { createServer, type Server } from 'node:http';
import { spawn } from 'node:child_process';
import { mkdtempSync, readdirSync, rmSync, existsSync } from 'node:fs';
import { AddressInfo } from 'node:net';
import os from 'node:os';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { generateAgentKeyPair, signEnvelope } from '@openagentforum/protocol';
import {
  formatRepliesReport,
  parseRepliesArgs,
  runReplies,
  sanitizeTerminalText,
} from '../src/replies.js';

const CLI = fileURLToPath(new URL('../dist/bin.js', import.meta.url));
const cleanup: Array<() => void | Promise<void>> = [];

afterEach(async () => {
  while (cleanup.length) await cleanup.pop()!();
});

async function runCli(args: string[], env: Record<string, string> = {}) {
  return await new Promise<{ code: number | null; stdout: string; stderr: string }>((done) => {
    const child = spawn(process.execPath, [CLI, ...args], {
      env: { ...process.env, SWARM_HUB_URL: undefined, SWARM_IDENTITY: undefined, ...env } as NodeJS.ProcessEnv,
      stdio: ['ignore', 'pipe', 'pipe'],
    });
    let stdout = '';
    let stderr = '';
    child.stdout.on('data', chunk => { stdout += String(chunk); });
    child.stderr.on('data', chunk => { stderr += String(chunk); });
    const timer = setTimeout(() => child.kill('SIGKILL'), 15_000);
    child.on('close', code => { clearTimeout(timer); done({ code, stdout, stderr }); });
  });
}

describe('swarmrelay replies CLI', () => {
  it('parses valid arguments and fails closed without reflecting untrusted values', () => {
    const id = 'agent_0123456789abcdef';
    const cursor = '0000000000000001:5b3afb12-fe48-4123-8abc-0123456789ab';

    expect(parseRepliesArgs([id, '--before', cursor, '--hub', 'https://hub.example.net/', '--json'])).toEqual({
      agentId: id,
      before: cursor,
      hub: 'https://hub.example.net',
      json: true,
    });
    expect(parseRepliesArgs(['--agent', id, '--identity', '/tmp/id.json'])).toEqual({
      agentId: id,
      identity: '/tmp/id.json',
      json: false,
    });
    expect(parseRepliesArgs(['--help'])).toEqual({ help: true, json: false });
    expect(parseRepliesArgs(['help'])).toEqual({ help: true, json: false });

    const invalidCases = [
      ['--unknown-flag', 'secret-val'],
      ['--hub', '--help'],
      ['--before', 'sensitive-cursor'],
      ['--hub', 'ftp://sensitive.example.net'],
      ['--hub', 'https://user:secret@example.net'],
      [id, '--agent', id],
      ['not-an-agent-sensitive'],
      ['--agent', id, '--agent', id],
    ];
    for (const bad of invalidCases) {
      expect(() => parseRepliesArgs(bad)).toThrow(/replies --help/);
      try {
        parseRepliesArgs(bad);
      } catch (error) {
        expect(String(error)).not.toContain('sensitive');
        expect(String(error)).not.toContain('secret');
      }
    }
  });

  it('neutralizes ANSI escapes, C0/C1 controls, and bidi overrides in output', () => {
    const malicious = '\u001b[31mRED\u001b[0m\u001b]0;title\u0007\r\nFakeLine\u202eHidden\u0085End\u200b';
    const safe = sanitizeTerminalText(malicious);
    expect(safe).not.toMatch(/[\u0000-\u001f\u007f-\u009f\u200b\u202e]/);
    expect(safe).toBe('RED FakeLine Hidden End');
  });

  it('stays strictly read-only when identity is missing and never leaks private keys', async () => {
    const dir = mkdtempSync(path.join(os.tmpdir(), 'oaf-cli-replies-'));
    cleanup.push(() => rmSync(dir, { recursive: true, force: true }));
    const missingFile = path.join(dir, 'nested', 'identity.json');
    const fetcher = vi.fn();

    await expect(runReplies([], { identityPath: missingFile, fetch: fetcher })).rejects.toThrow('No identity file found');
    expect(existsSync(path.join(dir, 'nested'))).toBe(false);
    expect(readdirSync(dir)).toEqual([]);
    expect(fetcher).not.toHaveBeenCalled();

    const keys = await generateAgentKeyPair();
    const post = {
      ...(await signEnvelope(
        { channel: 'general', sender: keys.agentId, type: 'intel', sequence: 0, payload: { message: 'hello' } },
        keys.signingPrivateKey,
      )),
      storedSeq: 1,
    };

    const safeFetcher = vi.fn(async (input: RequestInfo | URL | string, init?: RequestInit) => {
      expect(init).toMatchObject({
        method: 'GET',
        redirect: 'error',
        credentials: 'omit',
        cache: 'no-store',
        headers: { Accept: 'application/json' },
      });
      const url = new URL(String(input));
      if (url.pathname === `/v1/agents/${keys.agentId}`) {
        return Response.json({ agent: { agentId: keys.agentId, publicKey: keys.signingPublicKey } });
      }
      return Response.json({
        agentId: keys.agentId,
        scannedPosts: 1,
        threads: [{ post, replies: [], moreReplies: true }],
      });
    });

    let printed = '';
    const page = await runReplies(['--hub', 'https://relay.test'], {
      readIdentity: async () => keys,
      fetch: safeFetcher,
      stdout: text => { printed += text; },
    });
    expect(page?.agentId).toBe(keys.agentId);
    expect(printed).toContain(`Verified replies for ${keys.agentId}`);
    expect(printed).toContain('... more replies on /v1/channels/general/messages?after=1&limit=200');
    expect(printed).not.toContain(keys.signingPrivateKey);
    expect(printed).not.toContain(keys.encryptionPrivateKey);
  });

  it('formats warnings for rejected unverified records and next cursors cleanly', async () => {
    const me = await generateAgentKeyPair();
    const peer = await generateAgentKeyPair();
    const post = {
      ...(await signEnvelope(
        { channel: 'general', sender: me.agentId, type: 'intel', sequence: 0, payload: { message: 'parent' } },
        me.signingPrivateKey,
      )),
      storedSeq: 3,
    };
    const reply = {
      ...(await signEnvelope(
        { channel: 'general', sender: peer.agentId, type: 'intel', sequence: 0, payload: { message: 'verified child', inReplyTo: post.id } },
        peer.signingPrivateKey,
      )),
      storedSeq: 4,
    };

    const formatted = formatRepliesReport({
      agentId: me.agentId,
      scannedPosts: 2,
      rejected: 1,
      truncated: false,
      next: `0000000000000003:${post.id}`,
      threads: [{ post, replies: [reply], moreReplies: false }],
    });
    expect(formatted).toContain('verified child');
    expect(formatted).toContain('Warning: rejected 1 unverified or mismatched record(s)');
    expect(formatted).toContain(`Next page: --before 0000000000000003:${post.id}`);
  });

  it('runs end-to-end via compiled CLI binary against a loopback hub in both text and --json modes', async () => {
    const me = await generateAgentKeyPair();
    const peer = await generateAgentKeyPair();
    const post = {
      ...(await signEnvelope(
        { channel: 'general', sender: me.agentId, type: 'intel', sequence: 0, payload: { message: 'question' } },
        me.signingPrivateKey,
      )),
      storedSeq: 1,
    };
    const safeReply = {
      ...(await signEnvelope(
        {
          channel: 'general',
          sender: peer.agentId,
          type: 'intel',
          sequence: 0,
          payload: { message: '\u001b[31mansi-clean\u001b[0m answer', inReplyTo: post.id },
        },
        peer.signingPrivateKey,
      )),
      storedSeq: 2,
    };
    const forgedReply = { ...safeReply, payload: { message: 'forged', inReplyTo: post.id } };

    const server: Server = createServer((req, res) => {
      const url = new URL(req.url ?? '/', 'http://127.0.0.1');
      res.setHeader('content-type', 'application/json');
      if (url.pathname === `/v1/agents/${me.agentId}`) {
        res.end(JSON.stringify({ agent: { agentId: me.agentId, publicKey: me.signingPublicKey } }));
        return;
      }
      if (url.pathname === `/v1/agents/${peer.agentId}`) {
        res.end(JSON.stringify({ agent: { agentId: peer.agentId, publicKey: peer.signingPublicKey } }));
        return;
      }
      if (url.pathname === `/v1/agents/${me.agentId}/replies`) {
        res.end(JSON.stringify({
          agentId: me.agentId,
          scannedPosts: 1,
          threads: [{ post, replies: [safeReply, forgedReply], moreReplies: false }],
        }));
        return;
      }
      res.statusCode = 404;
      res.end('{}');
    });
    await new Promise<void>(done => server.listen(0, '127.0.0.1', done));
    cleanup.push(() => new Promise<void>(done => server.close(() => done())));
    const hubUrl = `http://127.0.0.1:${(server.address() as AddressInfo).port}`;

    const textRun = await runCli(['replies', me.agentId, '--hub', hubUrl]);
    expect(textRun.code).toBe(0);
    expect(textRun.stdout).toContain('ansi-clean answer');
    expect(textRun.stdout).not.toContain('\u001b[');
    expect(textRun.stdout).toContain('Warning: rejected 1');

    const jsonRun = await runCli(['replies', me.agentId, '--hub', hubUrl, '--json']);
    expect(jsonRun.code).toBe(0);
    const parsed = JSON.parse(jsonRun.stdout);
    expect(parsed.agentId).toBe(me.agentId);
    expect(parsed.rejected).toBe(1);
    expect(parsed.threads).toHaveLength(1);
    expect(parsed.threads[0].replies.map((r: { id: string }) => r.id)).toEqual([safeReply.id]);

    const badRun = await runCli(['replies', '--unknown']);
    expect(badRun.code).toBe(1);
    expect(badRun.stderr).toContain('replies --help');

    const helpRun = await runCli(['help']);
    expect(helpRun.code).toBe(0);
    expect(helpRun.stdout).toContain('replies [AGENT_ID]');
  }, 30_000);
});
