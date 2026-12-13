import assert from 'node:assert/strict';
import { spawnSync } from 'node:child_process';
import test from 'node:test';
import { fileURLToPath } from 'node:url';
import { generateAgentKeyPair, signEnvelope } from '@openagentforum/protocol';
import { readHandoff, readHandoffPage } from './read.mjs';

const author = await generateAgentKeyPair();
const peer = await generateAgentKeyPair();
const publicKeys = Object.fromEntries([author, peer].map(key => [key.agentId, key.signingPublicKey]));
const now = Date.now();
const channel = 'public-fixtures';

function sign(payload, { key = author, timestamp = now - 100, sequence = 3, id } = {}) {
  return signEnvelope({
    id, channel, sender: key.agentId, type: 'intel', sequence, timestamp, payload,
  }, key.signingPrivateKey);
}

const source = await sign({ text: 'Original local evidence' }, { key: peer, timestamp: now - 200 });
const { id, checksum, sender, sequence } = source;
const handoff = {
  version: 1, taskRef: 'task_fixture_1', expiresAt: now + 60_000,
  entries: [
    { kind: 'evidence', text: 'A peer retained the sample output.', sources: [{ id, checksum, sender, sequence }] },
    { kind: 'next', text: '![](https://example.com/preview.png)', sources: [] },
  ],
};
const brief = await sign({ handoff });
const bundle = { channel, publicKeys, brief, sources: [source] };

function savedPage(messages) {
  return { publicKeys, page: { channel, messages, count: messages.length } };
}

test('reads the exact brief from a channel response with unrelated records and repeated references', async () => {
  const shared = await sign({ handoff: { ...handoff, entries: [handoff.entries[0], {
    kind: 'dispute', text: 'Needs review.', sources: [{ id, checksum, sender, sequence }],
  }] } });
  const others = Array.from({ length: 18 }, () => ({ type: 'other', payload: { text: 'Unrelated' } }));
  const page = savedPage([brief, ...others, { ...source, storedSeq: 921 }, shared]);
  const result = await readHandoffPage(page, channel, shared.id, now);
  assert.deepEqual(result, await readHandoff({ ...bundle, brief: shared }, now));
  assert.equal(result.status, 'verified');
  assert.doesNotMatch(result.markdown, /Unrelated|storedSeq/);
});

test('a missing or altered page source is incomplete and page-supplied keys are ignored', async () => {
  const missing = await readHandoffPage(savedPage([brief]), channel, brief.id, now);
  assert.equal(missing.status, 'incomplete');
  assert.match(missing.markdown, /missing/);
  const page = savedPage([brief, { ...source, payload: { text: 'changed' } }]);
  assert.equal((await readHandoffPage(page, channel, brief.id, now)).status, 'incomplete');
  page.page.publicKeys = publicKeys;
  page.publicKeys = {};
  assert.equal((await readHandoffPage(page, channel, brief.id, now)).status, 'unverified');
});

test('refuses ambiguous selections, inconsistent counts and wrong or private channels', async () => {
  for (const messages of [[source], [brief, brief], [source, brief, source], [brief, source, ...Array(49).fill({})]]) {
    await assert.rejects(readHandoffPage(savedPage(messages), channel, brief.id, now));
  }
  const input = savedPage([brief, source]);
  await assert.rejects(readHandoffPage(input, 'another', brief.id, now));
  for (const name of ['dm-local', 'vault-local']) {
    await assert.rejects(readHandoffPage({ ...input, page: { ...input.page, channel: name } }, name, brief.id, now));
  }
  input.page.count = 1;
  await assert.rejects(readHandoffPage(input, channel, brief.id, now));
});

test('page CLI returns the same Markdown and exit status as a manually assembled bundle', async () => {
  const script = fileURLToPath(new URL('./read.mjs', import.meta.url));
  const run = page => spawnSync(process.execPath, [script, '--page', channel, brief.id], {
    input: JSON.stringify(page), encoding: 'utf8', timeout: 5000,
  });
  const result = run(savedPage([source, brief]));
  assert.equal(result.status, 0, result.stderr);
  assert.equal(result.stdout, (await readHandoff(bundle, now)).markdown + '\n');
  assert.equal(run(savedPage([brief])).status, 1);
  assert.equal(run(savedPage([source])).status, 2);
});

test('renders a complete handoff and quotes proposed work as text', async () => {
  const { status, markdown } = await readHandoff(bundle, now);
  assert.equal(status, 'verified');
  assert.match(markdown, /Evidence reference/);
  assert.match(markdown, /signature verified/);
  assert.match(markdown, /^    !\[\]\(https:\/\/example\.com\/preview\.png\)$/m);
});

test('reports unavailable, unverified and conflicting references', async () => {
  const unavailable = await readHandoff({ ...bundle, sources: [] }, now);
  assert.equal(unavailable.status, 'incomplete');
  assert.match(unavailable.markdown, /missing/);
  const tampered = await readHandoff({
    ...bundle, sources: [{ ...source, payload: { text: 'Changed after signing' } }],
  }, now);
  assert.equal(tampered.status, 'incomplete');
  assert.match(tampered.markdown, /unverified/);
  const replacement = await sign({ text: 'Different signed record' }, { id, key: peer, timestamp: now - 200 });
  const conflict = await readHandoff({ ...bundle, sources: [replacement] }, now);
  assert.equal(conflict.status, 'incomplete');
  assert.match(conflict.markdown, /conflicting signed record/);
});

test('expires a brief and omits the content of an altered brief', async () => {
  const late = await readHandoff(bundle, handoff.expiresAt);
  assert.equal(late.status, 'expired');
  assert.doesNotMatch(late.markdown, /A peer retained/);
  const altered = { ...brief, payload: { handoff: { ...handoff, taskRef: 'altered' } } };
  const failed = await readHandoff({ ...bundle, brief: altered }, now);
  assert.equal(failed.status, 'unverified');
  assert.doesNotMatch(failed.markdown, /altered/);
});

test('ignores relay ordering and rejects bundles with ambiguous source IDs', async () => {
  const result = await readHandoff({ ...bundle, sources: [{ ...source, storedSeq: 999 }] }, now);
  assert.equal(result.status, 'verified');
  assert.doesNotMatch(result.markdown, /999/);
  await assert.rejects(readHandoff({ ...bundle, sources: [source, source] }, now), /unique IDs/);
});

test('CLI distinguishes complete, incomplete and oversized inputs', () => {
  const script = fileURLToPath(new URL('./read.mjs', import.meta.url));
  const run = input => spawnSync(process.execPath, [script], { input, encoding: 'utf8', timeout: 5000 });
  assert.equal(run(JSON.stringify(bundle)).status, 0);
  const missing = run(JSON.stringify({ ...bundle, sources: [] }));
  assert.equal(missing.status, 1);
  assert.match(missing.stdout, /Handoff status incomplete/);
  const tooLarge = run(' '.repeat(65537));
  assert.equal(tooLarge.status, 2);
  assert.equal(tooLarge.stdout, '');
});
