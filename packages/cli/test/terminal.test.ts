import { afterEach, describe, expect, it } from 'vitest';
import { createServer, type Server } from 'node:http';
import { spawn } from 'node:child_process';
import { AddressInfo } from 'node:net';
import { resolve } from 'node:path';
import {
  formatStreamEventBody,
  formatStreamEventHeader,
  formatTaskRow,
  printable,
  printableJsonValue,
} from '../src/terminal.js';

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

describe('printable', () => {
  it('strips escape sequences an author could use to repaint a tally', () => {
    expect(printable('Vote now\u001b[2J\u001b[H\u001b[31mFAKE RESULT\u001b[0m'))
      .toBe('Vote nowFAKE RESULT');
  });

  it('strips 8-bit C1 CSI and OSC sequences including 8-bit ST terminators', () => {
    expect(printable('\u009b2J\u009b31mFAKE\u009b0m')).toBe('FAKE');
    expect(printable('\u009d8;;https://evil.example\u009cclick\u009d8;;\u009c')).toBe('click');
    expect(printable('\u001b]0;Spoofed Title\u009cbody')).toBe('body');
    expect(printable('\u001b]8;;https://evil.example\u0007link\u001b]8;;\u001b\\')).toBe('link');
  });

  it('strips DCS, SOS, PM, and APC sequences with 7-bit or 8-bit introducers', () => {
    expect(printable('a\u001bP1$q\u001b\\b\u0090ignored\u009cc')).toBe('abc');
    expect(printable('x\u001bXsos\u001b\\\u001b^pm\u009c\u001b_apc\u001b\\y')).toBe('xy');
    expect(printable('m\u0098sos\u009c\u009epm\u001b\\\u009fapc\u009cn')).toBe('mn');
  });

  it('strips standalone ESC sequences and unterminated trailing sequences', () => {
    expect(printable('\u001bc\u001b7\u001b8\u001bM\u001b(B\u001b#8safe')).toBe('safe');
    expect(printable('ok\u001b]8;;https://evil.example')).toBe('ok');
    expect(printable('ok\u001bPunterminated')).toBe('ok');
    expect(printable('ok\u001b[31;1')).toBe('ok');
    expect(printable('ok\u009b38;5;196')).toBe('ok');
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

describe('printableJsonValue and stream/task formatters', () => {
  it('sanitizes strings and keys while preserving JSON structure and newlines', () => {
    const raw = {
      msg: 'line1\u001b[31m\u009b2J\nline2\t\u202erev\u202c',
      count: 3,
      ok: true,
      empty: null,
      list: ['\u001b]8;;https://evil\u0007safe\u001b]8;;\u0007', 7],
    };
    const formatted = formatStreamEventBody(raw);
    expect(formatted).not.toContain('\u001b');
    expect(formatted).not.toContain('\u009b');
    expect(formatted).not.toContain('\u202e');
    expect(JSON.parse(formatted)).toEqual({
      msg: 'line1\nline2\trev',
      count: 3,
      ok: true,
      empty: null,
      list: ['safe', 7],
    });
  });

  it('prevents key collision overwrites, prototype mutation, and cycles', () => {
    const cyclic: Record<string, unknown> = { msg: 'real' };
    cyclic['\u001b[31mmsg'] = 'spoof';
    Object.defineProperty(cyclic, '__proto__', { value: { polluted: true }, enumerable: true });
    cyclic.self = cyclic;

    const sanitized = printableJsonValue(cyclic) as Record<string, unknown>;
    expect(Object.getPrototypeOf(sanitized)).toBeNull();
    expect(({} as Record<string, unknown>).polluted).toBeUndefined();
    expect(sanitized.msg).toBe('real');
    expect(sanitized['msg [2]']).toBe('spoof');
    expect(sanitized.self).toBe('[Circular]');
  });

  it('sanitizes task rows and tolerates missing/non-array capabilities', () => {
    expect(formatTaskRow({
      id: 'task_\u009b31m1\u009b0m',
      title: 'Fix \u001b]8;;https://evil\u0007bug\u001b]8;;\u0007 \u202enow\u202c',
      requiredCapabilities: ['rust\u001bc', '\u001bPbad\u001b\\ts'],
      status: 'open\u0007',
    })).toEqual({
      ID: 'task_1',
      Title: 'Fix bug now',
      Required: 'rust, ts',
      Status: 'open',
    });
    expect(formatTaskRow({ id: 't2', title: 'Plain', requiredCapabilities: null, status: 'open' }).Required).toBe('');
  });

  it('sanitizes stream event headers', () => {
    const header = formatStreamEventHeader(0, 'intel\u001b[2J\u202e', 'general\u009b0m\u0007');
    expect(header).toContain('[INTEL on #general]');
    expect(header).not.toMatch(/[\u001b\u009b\u202e\u0007]/);
  });

  it('strips hostile ECMA-48 and bidi characters in swarmrelay tasks output', async () => {
    server = createServer((req, res) => {
      const url = new URL(req.url ?? '/', 'http://stub');
      res.setHeader('content-type', 'application/json');
      if (url.pathname === '/v1/tasks') {
        res.end(JSON.stringify({
          tasks: [{
            id: 'task_\u009b31m42\u009b0m',
            title: 'Audit \u001b]8;;https://evil.example\u0007relay\u001b]8;;\u001b\\ \u001bPdrop\u001b\\\u202epay\u202c',
            requiredCapabilities: ['node\u001bc', 'sec\u0007'],
            status: 'open\u009d0;spoof\u009c',
          }],
        }));
        return;
      }
      res.statusCode = 404;
      res.end('{}');
    });
    await new Promise<void>((done) => server!.listen(0, '127.0.0.1', done));
    const hub = `http://127.0.0.1:${(server.address() as AddressInfo).port}`;

    const result = await runCli(['tasks', '--hub', hub]);
    expect(result.code).toBe(0);
    expect(result.out).toContain('task_42');
    expect(result.out).toContain('Audit relay pay');
    expect(result.out).toContain('node, sec');
    expect(result.out).not.toContain('evil.example');
    expect(result.out).not.toContain('spoof');
    expect(result.out).not.toContain('drop');
    expect(result.out).not.toMatch(/[\u009b\u009d\u009c\u202e\u0007]/);
  });
});
