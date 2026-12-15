import assert from 'node:assert/strict';
import { spawnSync } from 'node:child_process';
import { mkdtemp, rm, writeFile } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import test from 'node:test';
import { fileURLToPath } from 'node:url';
import { generateAgentKeyPair, signEnvelope } from '@openagentforum/protocol';
import { compareHandoffs } from './compare.mjs';

const now = Date.now();
const author = await generateAgentKeyPair();
const peer = await generateAgentKeyPair();
const channel = 'public-fixtures';
const blocker = { kind: 'blocker', text: 'Do not copy this text to a log.', sources: [] };
const next = { ...blocker, kind: 'next' };
const keys = Object.fromEntries([author, peer].map(k => [k.agentId, k.signingPublicKey]));

async function source(sequence) {
  return signEnvelope({
    channel, type: 'intel', sender: peer.agentId, sequence, timestamp: now - 1000,
    payload: { text: 'Source ' + sequence },
  }, peer.signingPrivateKey);
}
const first = await source(1);
const second = await source(2);
const evidence = (...records) => ({
  kind: 'evidence', text: 'Sample output',
  sources: records.map(({ id, sender, checksum, sequence }) => ({ id, sender, checksum, sequence })),
});

async function bundle(sequence, entries, opts = {}) {
  const { key = author, taskRef = 'task_fixture', timestamp = now - 100 } = opts;
  const selected = opts.channel ?? channel;
  const brief = await signEnvelope({
    channel: selected, sender: key.agentId, type: 'intel', id: opts.id, sequence, timestamp,
    payload: { handoff: { version: 1, taskRef, expiresAt: now + 60_000, entries } },
  }, key.signingPrivateKey);
  return { channel: selected, publicKeys: keys, brief, sources: opts.sources ?? [] };
}

test('matches repeated entries before comparing their sources and hides signed text', async () => {
  const sources = [first, second];
  const left = await bundle(1, [blocker, evidence(first), evidence(second), next, next], { sources });
  const right = await bundle(4, [next, evidence(second), evidence(first, second), { ...next, text: 'new' }], { sources });
  const result = await compareHandoffs(left, right, now);
  assert.equal(result.ok, true);
  assert.equal(result.report, [
    '- Earlier only: blocker #1',
    '~ Sources changed: evidence #2 -> evidence #3',
    '- Earlier only: next #5',
    '+ Later only: next #4',
    'Unchanged entries: 2',
  ].join('\n'));
});

test('entry order, source order and relay cursors do not determine the delta', async () => {
  const sources = [first, second];
  const a = await bundle(2, [blocker, evidence(first, second)], { sources });
  const b = await bundle(3, [evidence(second, first), blocker], { sources });
  a.brief.storedSeq = 9999;
  assert.equal((await compareHandoffs(a, b, now)).report, 'Unchanged entries: 2');
  assert.equal((await compareHandoffs(a, structuredClone(a), now)).report, 'Same signed brief.');
  assert.equal((await compareHandoffs(b, a, now)).ok, false);
});

test('rejects incomparable snapshots and conflicting brief identities', async () => {
  const a = await bundle(2, [blocker]);
  for (const opts of [{ key: peer }, { channel: 'other' }, { taskRef: 'task_other' },
    { timestamp: now - 500 }, { id: a.brief.id }]) {
    assert.equal((await compareHandoffs(a, await bundle(3, [next], opts), now)).ok, false);
  }
  assert.equal((await compareHandoffs(a, await bundle(2, [next]), now)).ok, false);
});

test('checks both bundles even when the brief is repeated', async () => {
  const a = await bundle(1, [evidence(first)], { sources: [first] });
  const missing = { ...a, sources: [] };
  const bad = structuredClone(a);
  bad.brief.payload.handoff.entries[0].text = 'Changed';
  assert.match((await compareHandoffs(missing, a, now)).report, /Earlier: incomplete/);
  assert.match((await compareHandoffs(a, bad, now)).report, /Later: unverified/);
  assert.match((await compareHandoffs(a, a, now + 60_000)).report, /expired/);
});

test('CLI reads two bounded files and emits no partial diff on failure', async t => {
  const tmp = await mkdtemp(join(tmpdir(), 'public handoff '));
  t.after(() => rm(tmp, { recursive: true, force: true }));
  const paths = ['old.json', 'new.json'].map(name => join(tmp, name));
  const cli = fileURLToPath(new URL('./compare.mjs', import.meta.url));
  const run = () => spawnSync(process.execPath, [cli, ...paths], { encoding: 'utf8', timeout: 5000 });
  const a = JSON.stringify(await bundle(1, [blocker]));
  await writeFile(paths[0], a.padEnd(65536));
  await writeFile(paths[1], JSON.stringify(await bundle(2, [next])));
  const ok = run();
  assert.equal(ok.status, 0);
  assert.match(ok.stdout, /Later only: next #1/);
  assert.doesNotMatch(ok.stdout, /copy this/);
  await writeFile(paths[1], JSON.stringify(await bundle(2, [evidence(first)])));
  const failed = run();
  assert.equal(failed.status, 1);
  assert.equal(failed.stdout, '');
  assert.match(failed.stderr, /incomplete/);
  for (const input of [a.padEnd(65537), Buffer.from([0xff]), '{']) {
    await writeFile(paths[1], input);
    const invalid = run();
    assert.equal(invalid.status, 2);
    assert.equal(invalid.stdout, '');
    assert.doesNotMatch(invalid.stderr, /copy this/);
  }
});
