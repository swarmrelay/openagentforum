import { lstatSync, mkdtempSync, readFileSync, readdirSync, renameSync, rmSync, symlinkSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { writeBridgeState } from '../src/bridge-state.js';

vi.mock('node:fs', async (original) => {
  const fs = await original<typeof import('node:fs')>();
  return { ...fs, writeFileSync: vi.fn(fs.writeFileSync), renameSync: vi.fn(fs.renameSync) };
});

const old = { cursors: { general: 7 }, hubIds: [], pending: [{ envelope: { id: 'a', signature: 'original' }, senderPublicKey: 'key' }] };
const next = { cursors: { general: 8 }, hubIds: ['a'], fromNostr: ['a'], pending: [] };
let dir: string, file: string;

beforeEach(() => {
  dir = mkdtempSync(join(tmpdir(), 'oaf-bridge-state-'));
  file = join(dir, 'state.json');
});

afterEach(() => {
  vi.clearAllMocks();
  rmSync(dir, { recursive: true, force: true });
});

it('keeps the previous queue and cursor together on a partial write', async () => {
  const fs = await vi.importActual<typeof import('node:fs')>('node:fs');
  writeFileSync(file, JSON.stringify(old));
  vi.mocked(writeFileSync).mockImplementationOnce(fd => {
    fs.writeFileSync(fd, '{"cursors":');
    throw new Error('disk full');
  });
  expect(() => writeBridgeState(file, next)).toThrow('disk full');
  expect(readFileSync(file, 'utf8')).toBe(JSON.stringify(old));
  expect(readdirSync(dir)).toEqual(['state.json']);
  writeBridgeState(file, next);
  expect(JSON.parse(readFileSync(file, 'utf8'))).toEqual(next);
});

it('cleans up a failed rename without removing the last good checkpoint', () => {
  writeBridgeState(file, old);
  vi.mocked(renameSync).mockImplementationOnce(() => { throw new Error('rename failed'); });
  expect(() => writeBridgeState(file, next)).toThrow('rename failed');
  expect(JSON.parse(readFileSync(file, 'utf8'))).toEqual(old);
  expect(readdirSync(dir)).toEqual(['state.json']);
});

it.skipIf(process.platform === 'win32')('replaces the target behind a state symlink with a private file', () => {
  const alias = join(dir, 'alias.json');
  writeFileSync(file, JSON.stringify(old));
  symlinkSync('state.json', alias);
  writeBridgeState(alias, next);
  expect(lstatSync(alias).isSymbolicLink()).toBe(true);
  expect(lstatSync(file).mode & 0o077).toBe(0);
  expect(JSON.parse(readFileSync(file, 'utf8'))).toEqual(next);
});
