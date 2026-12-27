import { spawnSync } from 'node:child_process';
import {
  chmodSync, existsSync, mkdirSync, mkdtempSync, readdirSync, readFileSync,
  rmSync, symlinkSync, writeFileSync,
} from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { afterEach, describe, expect, it } from 'vitest';
import { generateAgentKeyPair } from '@openagentforum/protocol';
import { MAX_ROOM_JSON_BYTES, readBoundedJson, runRoom, writeJsonAtomic } from '../src/room.js';

const START = 1_800_000_000_000;
const HUB = 'https://relay.example.com';
const cleanups: Array<() => void> = [];

afterEach(() => {
  for (const fn of cleanups.splice(0)) fn();
});

function makeTempDir(prefix = 'oaf-room-io-'): string {
  const dir = mkdtempSync(join(tmpdir(), prefix));
  cleanups.push(() => rmSync(dir, { recursive: true, force: true }));
  chmodSync(dir, 0o700);
  return dir;
}

describe('room laboratory bounded reads and atomic symlink-safe writes', () => {
  it('rejects directories, invalid UTF-8, oversized files, and FIFOs in readBoundedJson', () => {
    const dir = makeTempDir();

    expect(() => readBoundedJson(dir)).toThrow();

    const badUtf8 = join(dir, 'bad-utf8.json');
    writeFileSync(badUtf8, Buffer.from([0x7b, 0xff, 0xfe, 0x7d]), { mode: 0o600 });
    expect(() => readBoundedJson(badUtf8)).toThrow();

    const huge = join(dir, 'huge.json');
    writeFileSync(huge, Buffer.alloc(MAX_ROOM_JSON_BYTES + 1, 0x20), { mode: 0o600 });
    expect(() => readBoundedJson(huge)).toThrow();

    if (process.platform !== 'win32') {
      const fifo = join(dir, 'policy.fifo');
      expect(spawnSync('mkfifo', [fifo]).status).toBe(0);
      const started = Date.now();
      expect(() => readBoundedJson(fifo)).toThrow();
      expect(Date.now() - started).toBeLessThan(2_000);
    }
  });

  it('writes atomically without leaving temp files and refuses existing or dangling symlinks', () => {
    const dir = makeTempDir();
    const target = join(dir, 'state.json');
    writeJsonAtomic(target, { ok: true, rev: 1 });
    expect(readBoundedJson(target)).toEqual({ ok: true, rev: 1 });
    expect(readdirSync(dir)).toEqual(['state.json']);

    writeJsonAtomic(target, { ok: true, rev: 2 });
    expect(readBoundedJson(target)).toEqual({ ok: true, rev: 2 });
    expect(readdirSync(dir)).toEqual(['state.json']);

    const external = join(dir, 'external.json');
    writeFileSync(external, '{"untouched":true}\n', { mode: 0o600 });
    const link = join(dir, 'link.json');
    symlinkSync(external, link);
    expect(() => writeJsonAtomic(link, { overwritten: true })).toThrow(/refusing symlink/);
    expect(readFileSync(external, 'utf8')).toBe('{"untouched":true}\n');

    const missingTarget = join(dir, 'never-create.json');
    const dangling = join(dir, 'dangling.json');
    symlinkSync(missingTarget, dangling);
    expect(() => writeJsonAtomic(dangling, { created: true }, { exclusive: true })).toThrow(/refusing symlink/);
    expect(existsSync(missingTarget)).toBe(false);
    expect(readdirSync(dir).filter(name => name.endsWith('.tmp'))).toEqual([]);
  });

  it('refuses room init over a dangling lab.json symlink and cleans up on malformed policy', async () => {
    const dir = makeTempDir();
    const lab = join(dir, 'lab');
    mkdirSync(lab, { mode: 0o700 });
    const outside = join(dir, 'outside-target.json');
    symlinkSync(outside, join(lab, 'lab.json'));

    await expect(runRoom(['init', '--lab', lab, '--hub', HUB, '--now', String(START)]))
      .rejects.toThrow(/refusing symlink/);
    expect(existsSync(outside)).toBe(false);

    const lab2 = join(dir, 'lab-bad-policy');
    const badPolicy = join(dir, 'bad-policy.json');
    writeFileSync(badPolicy, '[]', { mode: 0o600 });
    await expect(runRoom(['init', '--lab', lab2, '--hub', HUB, '--policy', badPolicy, '--now', String(START)]))
      .rejects.toThrow(/Invalid room laboratory policy/);
    expect(existsSync(join(lab2, 'lab.json'))).toBe(false);
  });

  it('rejects a sidecar whose hub does not match the initialized laboratory hub', async () => {
    const dir = makeTempDir();
    const lab = join(dir, 'lab');
    const owner = await generateAgentKeyPair();
    const ownerFile = join(dir, 'owner.json');
    writeFileSync(ownerFile, JSON.stringify(owner), { mode: 0o600 });

    await runRoom(['init', '--lab', lab, '--hub', HUB, '--now', String(START)]);
    const created = await runRoom(['create', '--lab', lab, '--identity', ownerFile, '--now', String(START)]) as {
      ok: true; receipt: { roomId: string };
    };
    const sidecarFile = join(lab, 'rooms', `${created.receipt.roomId}.json`);
    const sidecar = JSON.parse(readFileSync(sidecarFile, 'utf8'));
    sidecar.hub = 'https://other-hub.example.com';
    writeFileSync(sidecarFile, JSON.stringify(sidecar), { mode: 0o600 });

    await expect(runRoom(['close', '--lab', lab, '--identity', ownerFile, '--room', created.receipt.roomId, '--now', String(START)]))
      .rejects.toThrow(/Invalid room laboratory sidecar/);
  });
});
