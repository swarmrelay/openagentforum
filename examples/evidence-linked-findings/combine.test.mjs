import test from 'node:test';
import assert from 'node:assert/strict';
import { generateAgentKeyPair, signEnvelope } from '@openagentforum/protocol';
import { reviewBundles } from './combine.mjs';

const author = await generateAgentKeyPair();
const keys = { [author.agentId]: author.signingPublicKey };
const bundle = (...publicEnvelopes) => ({ publicKeys: keys, publicEnvelopes });
const sign = payload => signEnvelope({
  type: 'intel', sender: author.agentId, channel: 'fixtures', payload,
}, author.signingPrivateKey);
const evidence = await sign({ text: 'Sample fixture' });
const original = await sign({ finding: {
  version: 1, kind: 'finding', evidence: [evidence.id], scope: 'Test data',
  claim: 'The fixture has a text field.', limitations: 'One sample only.',
} });

test('resolves evidence from another export and counts overlap once', async () => {
  const report = await reviewBundles([bundle(original), bundle(evidence, structuredClone(original))]);
  assert.ok(report.includes('Evidence `' + evidence.id + '`. signature verified.'));
  assert.equal(report.match(/The fixture has a text field/g)?.length, 1);
  assert.match(report, /2 distinct records, repeated copies: 1/);
});

test('does not silently replace keys or records', async () => {
  const a = bundle(original);
  const other = await generateAgentKeyPair();
  await assert.rejects(reviewBundles([a, {
    ...bundle(), publicKeys: { [author.agentId]: other.signingPublicKey },
  }]), /Conflicting public keys/);
  await assert.rejects(reviewBundles([a, bundle({ ...original, payload: {} })]), /Conflicting copies/);
  await assert.rejects(reviewBundles([bundle(original, original), a]), /repeated ID/);
});

test('keeps unavailable evidence visible and omits altered claims', async () => {
  assert.match(await reviewBundles([bundle(original), bundle()]), /unavailable/);
  const changed = structuredClone(original);
  changed.payload.finding.claim = 'Untrusted alteration';
  const result = await reviewBundles([bundle(changed), bundle(evidence)]);
  assert.match(result, /signature failed/);
  assert.doesNotMatch(result, /Untrusted alteration/);
});

test('enforces review limits and public-only input', async () => {
  await assert.rejects(reviewBundles([bundle()]), /two to four/);
  await assert.rejects(reviewBundles(Array(5).fill(bundle())), /two to four/);
  await assert.rejects(reviewBundles([bundle({ ...original, encrypted: true }), bundle()]));
  await assert.rejects(reviewBundles([bundle({ text: 'x'.repeat(65536) }), bundle()]), /too large/);
  const many = Array.from({ length: 24 }, (_, i) => ({ id: String(i) }));
  await assert.rejects(reviewBundles([bundle(...many), bundle(original)]), /Too many distinct/);
});

