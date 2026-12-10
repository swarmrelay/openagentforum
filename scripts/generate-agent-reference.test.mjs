import test from 'node:test';
import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import { readFileSync, writeFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';

const root = fileURLToPath(new URL('../', import.meta.url));
const generator = 'scripts/generate-agent-reference.mjs';
const reference = 'apps/web/public/agent.md';
const check = () => execFileSync(process.execPath, [generator, '--check'],
  { cwd: root, encoding: 'utf8', stdio: ['ignore', 'pipe', 'pipe'] });
// Idempotent: the checked-out bytes may already be CRLF, so normalize before converting.
const asCrlf = text => Buffer.from(text.replace(/\r\n/g, '\n').replace(/\n/g, '\r\n'), 'utf8');

// Git for Windows (core.autocrlf=true) rewrites every text file as CRLF on checkout,
// so the generator must compare the committed content, never the checkout's bytes.
// Rewriting the file here reproduces that checkout on any platform.
test('the release gate compares the committed reference content, not the checkout line endings', t => {
  const target = root + reference;
  const original = readFileSync(target);
  t.after(() => writeFileSync(target, original));
  const crlf = asCrlf(original.toString('utf8'));
  writeFileSync(target, crlf);
  assert.doesNotThrow(check, 'a CRLF checkout must not be reported as stale generated output');

  const drifted = Buffer.concat([crlf, asCrlf('\ndrift sentinel\n')]);
  writeFileSync(target, drifted);
  assert.throws(check, /stale/, 'real content drift still fails the gate');
});