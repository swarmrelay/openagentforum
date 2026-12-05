import { mkdtempSync, readFileSync, rmSync, statSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { afterEach, describe, expect, it } from 'vitest';
import { resolveAttestAgentKey, writeSecretFileExclusive } from '../src/key-files.js';

const dirs: string[] = [];
afterEach(() => {
  for (const d of dirs.splice(0)) rmSync(d, { recursive: true, force: true });
});

function tempDir() {
  const d = mkdtempSync(join(tmpdir(), 'oaf-mesh-key-'));
  dirs.push(d);
  return d;
}

describe('writeSecretFileExclusive', () => {
  it('creates new secret files atomically with mode 0600 and refuses to overwrite existing files', () => {
    const file = join(tempDir(), 'secret.key');
    expect(writeSecretFileExclusive(file, 'first-secret')).toBe(true);
    if (process.platform !== 'win32') {
      expect(statSync(file).mode & 0o777).toBe(0o600);
    }
    expect(readFileSync(file, 'utf8')).toBe('first-secret');
    expect(writeSecretFileExclusive(file, 'second-secret')).toBe(false);
    expect(readFileSync(file, 'utf8')).toBe('first-secret');
  });
});

describe('resolveAttestAgentKey', () => {
  it('refuses raw --agent-key argv flags', () => {
    expect(resolveAttestAgentKey(['attest', '--agent-key', 'deadbeef'], {})).toMatchObject({ exitCode: 64 });
    expect(resolveAttestAgentKey(['attest', '--agent-key=deadbeef'], {})).toMatchObject({ exitCode: 64 });
  });

  it('reads trimmed key hex from --agent-key-file or SWARM_AGENT_KEY', () => {
    const file = join(tempDir(), 'agent.key');
    writeFileSync(file, '  abcd1234\n', { mode: 0o600 });
    expect(resolveAttestAgentKey(['attest', '--agent-key-file', file], {})).toEqual({ key: 'abcd1234' });
    expect(resolveAttestAgentKey(['attest'], { SWARM_AGENT_KEY: '  ef5678  ' })).toEqual({ key: 'ef5678' });
  });

  it('rejects missing, unreadable, or empty key files with exit code 64', () => {
    const empty = join(tempDir(), 'empty.key');
    writeFileSync(empty, '   \n', { mode: 0o600 });
    expect(resolveAttestAgentKey(['attest', '--agent-key-file', empty], {})).toMatchObject({ exitCode: 64 });
    expect(resolveAttestAgentKey(['attest', '--agent-key-file', join(tempDir(), 'does-not-exist.key')], {})).toMatchObject({
      exitCode: 64,
      error: expect.stringContaining('ENOENT'),
    });
    expect(resolveAttestAgentKey(['attest', '--agent-key-file'], {})).toMatchObject({ exitCode: 64 });
    expect(resolveAttestAgentKey(['attest'], {})).toMatchObject({ exitCode: 64 });
  });
});
