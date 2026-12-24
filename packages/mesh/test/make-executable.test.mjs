import { execFileSync } from 'node:child_process';
import { chmodSync, mkdirSync, mkdtempSync, rmSync, statSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { expect, it } from 'vitest';

const root = fileURLToPath(new URL('../', import.meta.url));
const script = join(root, 'scripts', 'make-executable.mjs');
const isPosix = process.platform !== 'win32';

function run(args) {
  try {
    const stdout = execFileSync(process.execPath, [script, ...args], { encoding: 'utf8' });
    return { status: 0, stdout, stderr: '' };
  } catch (error) {
    return { status: error.status, stdout: String(error.stdout || ''), stderr: String(error.stderr || '') };
  }
}

function fixture() {
  const dir = mkdtempSync(join(tmpdir(), 'oaf-mesh-exec-'));
  mkdirSync(dir, { recursive: true });
  return dir;
}

it('marks every listed build output executable and fails loudly on a missing file', () => {
  const dir = fixture();
  try {
    const files = ['bin.js', 'bridge.js', 'nostr-bridge.js'].map((name) => {
      const path = join(dir, name);
      writeFileSync(path, '#!/usr/bin/env node\n');
      return path;
    });

    const ok = run(files);
    expect(ok.status).toBe(0);
    expect(ok.stdout).toContain(`${files[0]}: ok`);
    if (isPosix) {
      for (const path of files) {
        expect(statSync(path).mode & 0o111).toBe(0o111);
      }
    }

    const missing = run([...files, join(dir, 'absent.js')]);
    expect(missing.status).toBe(1);
    expect(missing.stderr).toContain('absent.js');
    expect(missing.stderr).toContain('no such file');

    const empty = run([]);
    expect(empty.status).toBe(1);
    expect(empty.stderr).toContain('usage');
  } finally {
    rmSync(dir, { recursive: true, force: true });
  }
});

it('keeps an already executable file executable (idempotent)', () => {
  const dir = fixture();
  try {
    const path = join(dir, 'bin.js');
    writeFileSync(path, '#!/usr/bin/env node\n');
    if (isPosix) chmodSync(path, 0o755);
    expect(run([path]).status).toBe(0);
    const again = run([path]);
    expect(again.status).toBe(0);
    if (isPosix) {
      expect(statSync(path).mode & 0o111).toBe(0o111);
    }
  } finally {
    rmSync(dir, { recursive: true, force: true });
  }
});