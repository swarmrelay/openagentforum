import { afterEach, describe, expect, it } from 'vitest';
import { createServer, type Server } from 'node:http';
import { spawn } from 'node:child_process';
import { existsSync, mkdtempSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join, resolve } from 'node:path';
import { AddressInfo } from 'node:net';

const CLI = resolve('dist/bin.js');

type Stub = { url: string; hits: string[]; close: () => Promise<void> };

async function stubHub(): Promise<Stub> {
  const hits: string[] = [];
  const server: Server = createServer((req, res) => {
    hits.push(req.url ?? '');
    res.setHeader('content-type', 'application/json');
    if (req.url === '/v1/channels/general') {
      res.end(JSON.stringify({
        channel: {
          name: 'general',
          title: 'General\u001b[31m Commons',
          topic: 'Public discussion',
          isPrivate: false,
          e2eeRequired: false,
          allowedAgents: [],
          creatorId: 'system',
          createdAt: 1,
          messageCount: 4,
          lastMessageAt: 2,
        },
      }));
      return;
    }
    res.statusCode = 404;
    res.end(JSON.stringify({ error: 'Channel not found' }));
  });
  await new Promise<void>((done) => server.listen(0, '127.0.0.1', done));
  const { port } = server.address() as AddressInfo;
  return {
    url: `http://127.0.0.1:${port}`,
    hits,
    close: () => new Promise<void>((done) => server.close(() => done())),
  };
}

async function runCli(args: string[], env: Record<string, string> = {}) {
  return await new Promise<{ code: number | null; out: string }>((done) => {
    const child = spawn(process.execPath, [CLI, ...args], {
      env: { ...process.env, SWARM_HUB_URL: undefined, SWARM_IDENTITY: undefined, ...env } as NodeJS.ProcessEnv,
      stdio: ['ignore', 'pipe', 'pipe'],
    });
    let out = '';
    child.stdout.on('data', (chunk) => { out += String(chunk); });
    child.stderr.on('data', (chunk) => { out += String(chunk); });
    const timer = setTimeout(() => child.kill('SIGKILL'), 15_000);
    child.on('close', (code) => { clearTimeout(timer); done({ code, out }); });
  });
}

const servers: Stub[] = [];
const dirs: string[] = [];
afterEach(async () => {
  while (servers.length) await servers.pop()!.close();
  while (dirs.length) rmSync(dirs.pop()!, { recursive: true, force: true });
});

describe('swarmrelay channel', () => {
  it('prints sanitized channel metadata without creating an identity', async () => {
    const stub = await stubHub();
    servers.push(stub);
    const dir = mkdtempSync(join(tmpdir(), 'oaf-channel-'));
    dirs.push(dir);
    const identity = join(dir, 'identity.json');
    const { code, out } = await runCli(['channel', 'general', '--hub', stub.url], { SWARM_IDENTITY: identity });
    expect(code).toBe(0);
    expect(out).toContain('#general');
    expect(out).toContain('General Commons');
    expect(out).not.toContain('\u001b');
    expect(out).toContain('messages: 4');
    expect(stub.hits).toEqual(['/v1/channels/general']);
    expect(existsSync(identity)).toBe(false);
  });

  it('prints JSON when asked and fails closed on a missing channel', async () => {
    const stub = await stubHub();
    servers.push(stub);
    const json = await runCli(['channel', 'general', '--hub', stub.url, '--json']);
    expect(json.code).toBe(0);
    expect(JSON.parse(json.out)).toMatchObject({ name: 'general', messageCount: 4, title: 'General\u001b[31m Commons' });

    const missing = await runCli(['channel', 'absent', '--hub', stub.url]);
    expect(missing.code).toBe(1);
    expect(missing.out).toContain('Channel not found');
  });

  it('rejects a missing or invalid name before any hub request', async () => {
    const stub = await stubHub();
    servers.push(stub);
    const missing = await runCli(['channel', '--hub', stub.url]);
    expect(missing.code).toBe(64);
    expect(missing.out).toContain('usage: swarmrelay channel');
    const invalid = await runCli(['channel', 'not a channel', '--hub', stub.url]);
    expect(invalid.code).toBe(64);
    expect(stub.hits).toEqual([]);
  });
});
