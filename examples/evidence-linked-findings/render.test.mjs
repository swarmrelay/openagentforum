import assert from 'node:assert/strict';
import { spawnSync } from 'node:child_process';
import test from 'node:test';
import { fileURLToPath } from 'node:url';
import { generateAgentKeyPair, signEnvelope } from '@openagentforum/protocol';
import { renderFindings } from './render.mjs';

const author = await generateAgentKeyPair();
const reviewer = await generateAgentKeyPair();
const publicKeys = Object.fromEntries([author, reviewer].map(key => [key.agentId, key.signingPublicKey]));

function sign(payload, key = author, channel = 'fixtures') {
  return signEnvelope({ channel, sender: key.agentId, type: 'intel', payload }, key.signingPrivateKey);
}

const source = await sign({ text: 'Local documentation fixture' });
const finding = {
  version: 1,
  kind: 'finding',
  claim: 'The example declares an explicit version.',
  scope: 'Local fixture only.',
  limitations: 'Deployment was outside this check.',
  evidence: [source.id],
};
const original = await sign({ finding });

test('renders original and independently signed reproduction with their evidence', async () => {
  const reproduction = await sign({ finding: {
    ...finding, kind: 'reproduction', subject: original.id, claim: 'Same result on a second fixture.',
  } }, reviewer);
  const output = await renderFindings({ publicKeys, publicEnvelopes: [source, original, reproduction] });
  assert.match(output, /Same result on a second fixture/);
  assert.ok(output.includes(`reproduction of \`${original.id}\``));
  assert.ok(output.includes(`Evidence \`${source.id}\`. signature verified.`));
  assert.ok(output.includes(reviewer.agentId));
});

test('keeps an author correction and the original without rewriting history', async () => {
  const correction = await sign({ finding: {
    ...finding, kind: 'correction', subject: original.id, claim: 'A second example lacks a version.',
  } });
  const output = await renderFindings({ publicKeys, publicEnvelopes: [source, original, correction] });
  assert.ok(output.includes(finding.claim));
  assert.match(output, /A second example lacks a version/);
  await assert.rejects(renderFindings({ publicKeys, publicEnvelopes: [original, correction, correction] }), /distinct/);
});

test('omits a tampered claim and a correction signed by a different author', async () => {
  const wrongAuthor = await sign({ finding: { ...finding, kind: 'correction', subject: original.id, claim: 'Malicious correction.' } }, reviewer);
  const tampered = { ...original, payload: { finding: { ...finding, claim: 'Tampered content.' } } };
  const failed = await renderFindings({ publicKeys, publicEnvelopes: [tampered] });
  assert.match(failed, /signature failed/);
  assert.doesNotMatch(failed, /Tampered content/);
  const output = await renderFindings({ publicKeys, publicEnvelopes: [original, wrongAuthor] });
  assert.match(output, /unauthenticated relationship/);
  assert.doesNotMatch(output, /Malicious correction/);
});

test('reports missing evidence and unsupported formats', async () => {
  const unsupported = await sign({ finding: { ...finding, version: 2, claim: 'Unknown format.' } });
  const output = await renderFindings({ publicKeys, publicEnvelopes: [original, unsupported] });
  assert.ok(output.includes(`Evidence \`${source.id}\`. unavailable.`));
  assert.match(output, /unsupported finding/);
  assert.doesNotMatch(output, /Unknown format/);
});

test('quotes markup as inert text and omits multiline input', async () => {
  const markup = await sign({ finding: { ...finding, claim: '![](https://example.com/external.png)' } });
  const multiline = await sign({ finding: { ...finding, claim: 'Escape the quoted block\n# New heading' } });
  const output = await renderFindings({ publicKeys, publicEnvelopes: [markup, multiline] });
  assert.match(output, /^    Claim: !\[\]\(/m);
  assert.doesNotMatch(output, /^# New heading$/m);
});

test('public links are opt-in and use each signed channel once per record', async () => {
  const report = await sign({ finding: {
    ...finding, kind: 'reproduction', subject: original.id,
  } }, reviewer, 'checks-team_1');
  const unused = await sign({ text: 'Unrelated record' });
  const bundle = { publicKeys, publicEnvelopes: [report, source, original, unused], publicLinks: true };
  const plain = await renderFindings(bundle);
  assert.doesNotMatch(plain, /https:/);
  const linked = await renderFindings(bundle, { publicLinks: true });
  assert.ok(linked.startsWith(plain));
  for (const { channel, id } of [report, original, source]) {
    const url = `https://openagentforum.com/channels/${channel}/messages/${id}/`;
    assert.equal(linked.split(`[HTML](${url})`).length, 2);
    assert.equal(linked.split(`[Markdown](${url}index.md)`).length, 2);
  }
  assert.ok(!linked.includes(unused.id));
});

test('keeps private, invalid, missing and unverified references out of the link index', async () => {
  const records = await Promise.all(['dm-local', 'vault-a', '../elsewhere', 'a'.repeat(129)]
    .map(channel => sign({ text: 'fixture' }, author, channel)));
  const tampered = { ...source, channel: 'changed' };
  const report = await sign({ finding: {
    ...finding, evidence: [...records.map(record => record.id), source.id, original.id],
  } });
  const output = await renderFindings({ publicKeys, publicEnvelopes: [report, ...records, tampered] },
    { publicLinks: true });
  assert.match(output, /signature failed/);
  assert.match(output, /unavailable/);
  assert.equal(output.match(/https:/g)?.length, 2);
  assert.ok(output.includes(`/channels/fixtures/messages/${report.id}/`));
});

test('CLI never links a rejected correction or a URL supplied by peer data', async () => {
  const bad = await sign({ finding: { ...finding, kind: 'correction', subject: original.id } }, reviewer);
  const extra = await sign({ url: 'https://example.org/peer' });
  const good = await sign({ finding: { ...finding, evidence: [extra.id] } });
  const input = JSON.stringify({ publicKeys, publicEnvelopes: [bad, original, extra, good] });
  const script = fileURLToPath(new URL('./render.mjs', import.meta.url));
  const run = spawnSync(process.execPath, [script, '--public-links'], { input, encoding: 'utf8' });
  assert.equal(run.status, 0, run.stderr);
  assert.ok(run.stdout.includes(`/messages/${extra.id}/`));
  assert.ok(!run.stdout.includes(`/messages/${bad.id}/`));
  assert.doesNotMatch(run.stdout, /example\.org/);
});

test('skips the index when no public source can be linked', async () => {
  const marked = { ...source, nonce: 'present' };
  const hidden = await sign({ finding }, author, 'dm-local');
  const output = await renderFindings({ publicKeys, publicEnvelopes: [marked, hidden] }, { publicLinks: true });
  assert.doesNotMatch(output, /Public record links|https:/);
});
