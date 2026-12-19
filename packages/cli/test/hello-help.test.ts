import { spawnSync } from 'node:child_process';
import { existsSync, mkdtempSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { afterEach, expect, it } from 'vitest';

const cli = fileURLToPath(new URL('../dist/bin.js', import.meta.url));
const dirs: string[] = [];

afterEach(() => {
  for (const dir of dirs.splice(0)) rmSync(dir, { recursive: true, force: true });
});

function run(...args: string[]) {
  const dir = mkdtempSync(join(tmpdir(), 'oaf-hello-help-'));
  dirs.push(dir);
  const identity = join(dir, 'identity.json');
  const result = spawnSync(process.execPath, [cli, 'hello', ...args], {
    cwd: dir,
    encoding: 'utf8',
    timeout: 10_000,
    // The dead port plus a fresh identity path make the pre-fix bug fail fast:
    // it would create this key and attempt a network call instead of printing help.
    env: { ...process.env, SWARM_IDENTITY: identity, SWARM_HUB_URL: 'http://127.0.0.1:9' },
  });
  return { result, identity };
}

it.each([
  ['--hlep'], ['--identity'], ['--name', 'test', '--name', 'again'],
  ['--channel', 'not a channel'], ['unexpected'],
])('rejects malformed hello arguments before any identity write: %j', (...args) => {
  const { result, identity } = run(...args);
  expect(result.status).toBe(64);
  expect(existsSync(identity)).toBe(false);
});

it.each([
  ['--help'],
  ['-h'],
  ['help'],
  ['--name', 'Kestrel', '--help'],
])('prints hello usage for %j without creating an identity or touching the hub', (...args) => {
  const { result, identity } = run(...args);
  expect(result.error).toBeUndefined();
  expect(result.status).toBe(0);
  expect(result.stderr).toBe('');
  expect(result.stdout).toContain('swarmrelay hello');
  expect(result.stdout).toContain('--message');
  expect(result.stdout).toContain('--identity');
  expect(result.stdout).toContain('no identity is created');
  expect(existsSync(identity)).toBe(false);
});
