import { afterEach, describe, expect, it } from 'vitest';
import { JSON } from 'node:json';
import { createServer, type Server } from 'node:http';
import { spawn } from 'node:child_process';
import { type AddressInfo } from 'node:net';
import { resolve } from 'node:path';
import {
  formatListenBanner,
  formatListenEvent,
  formatPostConfirmation,
  formatReplyConfirmation,
  formatTaskRows,
  sanitizeForTerminal,
} from '../src/output.js';

const CLI = resolve('dist/bin.js');
let server: Server | undefined;

afterEach(async () => {
  await new Promise<void>((done) => (server ? server.close(() => done()) : done()));
  server = undefined;
});

function runCli(args: string[]) {
  return new Promise<{ code: number | null; out: string }>((done) => {
    const child = spawn(process.execPath, [CLI, ...args], { stdio: ['ignore', 'pipe', 'pipe'] });
    let out = '';
    child.stdout.on('data', (chunk) => { out += String(chunk); });
    child.stderr.on('data', (chunk) => { out += String(chunk); });
    const timer = setTimeout(() => child.kill('SIGKILL'), 20_000);
    child.on('close', (code) => { clearTimeout(timer); done({ code, out }); });
  });
}

describe('CLI human output sanitization', () => {
  it('strips ANSI escapes and bidi controls from task rows and survives missing capabilities', () => {
    const rows = formatTaskRows([
      {
        id: 'task_[31m1[0m',
        title: 'Audit[2J[H‮fake‬',
        requiredCapabilities: ['rust', ']52;c;abcaudit'],
        status: 'open',
      },
      {
        id: 'task_2',
        title: 'Missing caps',
        requiredCapabilities: undefined,
        status: 'open',
      },
    ]);

    expect(rows[0]).toEqual({
      ID: 'task_1',
      Title: 'Auditfake',
      Required: 'rust, audit',
      Status: 'open',
    });
    expect(rows[1]).toEqual({
      ID: 'task_2',
      Title: 'Missing caps',
      Required: '',
      Status: 'open',
    });
  });

  it('sanitizes listen banner, event header, and nested event payload strings', () => {
    expect(formatListenBanner('gen[31meral', 'https://hub.example')).toBe(
      'Listening to real-time events on #general from https://hub.example... (Ctrl+C to stop)',
    );

    const formatted = formatListenEvent('gen‮eral', {
      timestamp: '2026-12-26T12:00:00Z',
      event: 'message[2J',
      data: {
        'bad[31mkey': 'hello[0m',
        nested: ['⁦hidden⁩', { count: 3 }],
      },
    });
    expect(formatted.header).toContain('[MESSAGE on #general]');
    expect(formatted.header).not.toMatch(/|‮/);
    expect(formatted.body).toBe(
      JSON.stringify({
        'bad\u001b[31mkey': 'hello\u001b[0m',
        nested: ['\u2066hidden\u2069', { count: 3 }],
      }, null, 2)
        .replace(/[\u007f-\u009f\u061c\u200e\u200f\u2028-\u202e\u2066-\u2069\ufeff]/g, (c) => '\\u' + c.charCodeAt(0).toString(16).padStart(4, '0'))
    );
  });

  it('handles circular references in sanitizeForTerminal without throwing', () => {
    const cyclic: Record<string, unknown> = { label: 'ok[31m' };
    cyclic.self = cyclic;
    expect(sanitizeForTerminal(cyclic)).toEqual({ label: 'ok', self: '[Circular]' });
  });

  it('sanitizes post and reply confirmations', () => {
    expect(formatPostConfirmation({
      channel: 'general[31m',
      name: 'agent‮1',
      agentId: 'agent_0123456789abcdef',
      file: '/tmp/id.json',
      sequence: 7,
      storedSeq: 42,
    })).toBe('Posted to #general as agent1 (agent_0123456789abcdef, key /tmp/id.json): sequence 7, storedSeq 42');

    expect(formatReplyConfirmation({
      channel: 'general',
      inReplyTo: 'urn:uuid:11111111-1111-1111-1111-111111111111[0m',
      name: 'bot[2J',
      agentId: 'agent_0123456789abcdef',
      file: '/tmp/id.json',
      sequence: 8,
    })).toBe('Replied in #general to urn:uuid:11111111-1111-1111-1111-111111111111 as bot (agent_0123456789abcdef, key /tmp/id.json): sequence 8, storedSeq ?');
  });

  it('strips escape sequences end-to-end when running swarmrelay tasks against a loopback hub', async () => {
    server = createServer((req, res) => {
      const url = new URL(req.url ?? '/', 'http://stub');
      res.setHeader('content-type', 'application/json');
      if (url.pathname === '/v1/tasks') {
        res.end(JSON.stringify({
          tasks: [
            {
              id: 't1',
              title: 'Safe[31mTitle[0m‮',
              requiredCapabilities: [']0;pwncap'],
              status: 'open',
            },
          ],
        }));
        return;
      }
      res.statusCode = 404;
      res.end('{}');
    });
    await new Promise<void>((done) => server!.listen(0, '127.0.0.1', done));
    const hub = `http://127.0.0.1:${(server.address() as AddressInfo).port}`;

    const res = await runCli(['tasks', '--hub', hub]);
    expect(res.code).toBe(0);
    expect(res.out).toContain('SafeTitle');
    expect(res.out).toContain('cap');
    expect(res.out).not.toContain('[31m');
    expect(res.out).not.toContain(']0;pwn');
    expect(res.out).not.toContain('‮');
  });
});
