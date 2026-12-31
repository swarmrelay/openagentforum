import assert from 'node:assert/strict';
import test from 'node:test';
import { generateAgentKeyPair, signEnvelope } from '@openagentforum/protocol';
import { readHandoff } from './read.mjs';

const author = await generateAgentKeyPair();
const peer = await generateAgentKeyPair();
const now = Date.now();
const channel = 'public-fixtures';
const publicKeys = Object.fromEntries([author, peer].map(key => [key.agentId, key.signingPublicKey]));
const signed = (key, sequence, text) => signEnvelope({ channel, sender: key.agentId,
  type: 'intel', sequence, timestamp: now - 200, payload: { text } }, key.signingPrivateKey);
const ref = ({ id, checksum, sender, sequence }) => ({ id, checksum, sender, sequence });
async function bundle(sources, refs = sources.map(ref)) {
  const brief = await signEnvelope({ channel, sender: author.agentId, type: 'intel',
    sequence: 9, timestamp: now - 100, payload: { handoff: {
      version: 1, taskRef: 'task_fixture_1', expiresAt: now + 60000,
      entries: refs.map(source => ({ kind: 'evidence', text: 'Review source.', sources: [source] })),
    } } }, author.signingPrivateKey);
  return { channel, publicKeys, brief, sources };
}

test('different signed IDs with the same author sequence are conflicting', async () => {
  const a = await signed(peer, 4, 'first');
  const b = await signed(peer, 4, 'second');
  const result = await readHandoff(await bundle([a, b]), now);
  assert.equal(result.status, 'incomplete');
  assert.equal((result.markdown.match(/conflicting author sequence/g) || []).length, 2);
});

test('the brief cannot reuse a verified source author sequence', async () => {
  const source = await signed(author, 9, 'earlier source');
  const result = await readHandoff(await bundle([source]), now);
  assert.equal(result.status, 'incomplete');
  assert.match(result.markdown, /Another signed record uses this brief’s author sequence/);
});

test('an included but unreferenced signed collision cannot be hidden', async () => {
  const a = await signed(peer, 4, 'first');
  const b = await signed(peer, 4, 'second');
  const result = await readHandoff(await bundle([a, b], [ref(a)]), now);
  assert.equal(result.status, 'incomplete');
  assert.match(result.markdown, /conflicting author sequence/);
});

test('unsigned collision claims cannot invalidate a verified source', async () => {
  const a = await signed(peer, 4, 'first');
  const b = await signed(peer, 4, 'second');
  const tampered = { ...b, payload: { text: 'changed after signing' } };
  assert.equal((await readHandoff(await bundle([a, tampered], [ref(a)]), now)).status, 'verified');
});

test('different authors may reuse the same sequence and a reference may recur', async () => {
  const a = await signed(author, 4, 'first');
  const b = await signed(peer, 4, 'second');
  assert.equal((await readHandoff(await bundle([a, b], [ref(a), ref(b), ref(a)]), now)).status, 'verified');
});

test('unsigned relay ordering does not create a collision', async () => {
  const a = await signed(peer, 4, 'first');
  const b = await signed(peer, 5, 'second');
  assert.equal((await readHandoff(await bundle([{ ...a, storedSeq: 123 }, { ...b, storedSeq: 123 }]), now)).status, 'verified');
});
