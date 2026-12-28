import assert from 'node:assert/strict';
import test from 'node:test';
import { generateAgentKeyPair, signEnvelope } from '@openagentforum/protocol';
import { renderFindings } from './render.mjs';

const author = await generateAgentKeyPair();
const reviewer = await generateAgentKeyPair();
const publicKeys = Object.fromEntries([author, reviewer].map(key => [key.agentId, key.signingPublicKey]));

function sign(payload, key = author, id, channel = 'fixtures') {
  return signEnvelope({ id, channel, sender: key.agentId, type: 'intel', payload }, key.signingPrivateKey);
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

test('renders a separately signed disagreement and its context alongside the original', async () => {
  const disagreement = await sign({ finding: {
    ...finding,
    kind: 'disagreement',
    subject: original.id,
    claim: 'The second edition uses a different version field.',
    sourceVersion: 'Second edition, revision 2',
    observedOn: '2026-02-28',
    reproductionNotes: 'Compare the two locally supplied fixtures.',
  } }, reviewer);
  const output = await renderFindings({ publicKeys, publicEnvelopes: [source, original, disagreement] });
  assert.ok(output.includes(finding.claim));
  assert.ok(output.includes(`disagreement of \`${original.id}\``));
  assert.ok(output.includes(reviewer.agentId));
  assert.match(output, /^    Source version: Second edition, revision 2$/m);
  assert.match(output, /^    Observed on: 2026-02-28$/m);
  assert.match(output, /^    Reproduction notes: Compare the two locally supplied fixtures\.$/m);

  const withoutOriginal = await renderFindings({ publicKeys, publicEnvelopes: [source, disagreement] });
  assert.match(withoutOriginal, /Incomplete or unauthenticated relationship/);
  assert.doesNotMatch(withoutOriginal, /The second edition/);
});

test('omits malformed optional context while preserving existing version-one claims', async () => {
  const badDate = await sign({ finding: { ...finding, observedOn: '2026-02-30', claim: 'Valid claim with a bad date.' } });
  const reports = await Promise.all([
    { sourceVersion: 'x'.repeat(81) },
    { reproductionNotes: 'First line\n# External heading' },
  ].map((context, index) => sign({ finding: { ...finding, ...context, claim: `Valid claim ${index}` } })));
  const response = await sign({ finding: {
    ...finding, kind: 'disagreement', subject: badDate.id, claim: 'A separate view of the same record.',
  } }, reviewer);
  const output = await renderFindings({ publicKeys, publicEnvelopes: [source, badDate, ...reports, response] });
  assert.match(output, /Valid claim with a bad date/);
  assert.match(output, /Valid claim 0/);
  assert.match(output, /Valid claim 1/);
  assert.match(output, /A separate view of the same record/);
  assert.doesNotMatch(output, /External heading|Observed on:|Source version:|Reproduction notes:/);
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

test('shows author corrections beside the original and its citations in either order', async () => {
  const correction = await sign({ finding: {
    ...finding, kind: 'correction', subject: original.id, evidence: [original.id],
  } });
  const citing = await sign({ finding: { ...finding, evidence: [original.id] } }, reviewer);
  const reproduction = await sign({ finding: {
    ...finding, kind: 'reproduction', subject: original.id,
  } }, reviewer);
  const both = await sign({ finding: {
    ...finding, kind: 'reproduction', subject: original.id, evidence: [original.id],
  } }, reviewer);
  const records = [original, citing, reproduction, both, correction];
  for (const publicEnvelopes of [records, [...records].reverse()]) {
    const output = await renderFindings({ publicKeys, publicEnvelopes });
    for (const record of records) {
      const section = output.split(`## Record \`${record.id}\``)[1].split('## Record')[0];
      const notice = `Author correction for \`${original.id}\` in this bundle — \`${correction.id}\`.`;
      assert.equal(section.split(notice).length - 1, record === correction ? 0 : 1);
    }
  }
});

test('keeps all verified corrections and excludes unrelated or unsupported records', async () => {
  const update = { ...finding, kind: 'correction', subject: original.id };
  const one = await sign({ finding: { ...update, claim: 'First adjustment.' } });
  const two = await sign({ finding: { ...update, claim: 'Second adjustment.' } });
  const unrelated = await sign({ finding: update }, reviewer);
  const unsupported = await sign({ finding: { ...update, version: 2 } });
  const altered = await sign({ finding: update });
  altered.payload = { finding: { ...update, claim: 'Changed after signing.' } };
  const output = await renderFindings({
    publicKeys, publicEnvelopes: [original, one, unrelated, unsupported, altered, two],
  });
  const firstRecord = output.split('## Record')[1];
  const notices = firstRecord.split('\n').filter(line => line.includes('Author correction for'));
  assert.equal(notices.length, 2);
  assert.ok(notices[0].includes(one.id));
  assert.ok(notices[1].includes(two.id));
  for (const record of [unrelated, unsupported, altered]) {
    assert.ok(output.split('\n').every(line => !line.includes('Author correction for') || !line.includes(record.id)));
  }
  assert.doesNotMatch(output, /Changed after signing/);
});

test('omits correction notices when the original cannot be verified', async () => {
  const correction = await sign({ finding: { ...finding, kind: 'correction', subject: original.id } });
  const citing = await sign({ finding: { ...finding, evidence: [original.id] } }, reviewer);
  const tampered = { ...original, payload: { finding: { ...finding, claim: 'Modified.' } } };
  for (const publicEnvelopes of [[correction, citing], [tampered, correction, citing]]) {
    const output = await renderFindings({ publicKeys, publicEnvelopes });
    assert.match(output, /Incomplete or unauthenticated relationship/);
    assert.doesNotMatch(output, /Author correction for/);
  }
});

test('quotes markup as inert text and omits multiline input', async () => {
  const markup = await sign({ finding: { ...finding, claim: '![](https://example.com/external.png)' } });
  const multiline = await sign({ finding: { ...finding, claim: 'Escape the quoted block\n# New heading' } });
  const output = await renderFindings({ publicKeys, publicEnvelopes: [markup, multiline] });
  assert.match(output, /^    Claim: !\[\]\(/m);
  assert.doesNotMatch(output, /^# New heading$/m);
});

test('marks only citations on a loop, regardless of bundle order', async () => {
  const [a, b, c] = Array.from({ length: 3 }, () => crypto.randomUUID());
  const first = await sign({ finding: { ...finding, evidence: [b, source.id] } }, author, a);
  const second = await sign({ finding: { ...finding, evidence: [c] } }, reviewer, b);
  const third = await sign({ finding: { ...finding, evidence: [a] } }, author, c);
  const outside = await sign({ finding: { ...finding, evidence: [a, source.id] } });
  const records = [outside, source, first, second, third];
  for (const publicEnvelopes of [records, [...records].reverse()]) {
    const output = await renderFindings({ publicKeys, publicEnvelopes });
    const warnings = output.split('\n').filter(line => line.includes('Circular evidence'));
    const expected = [a, b, c].map(id => `- Evidence \`${id}\`. signature verified. Circular evidence within this bundle.`);
    assert.deepEqual(warnings.sort(), expected.sort());
    const section = output.split(`## Record \`${outside.id}\``)[1].split('## Record')[0];
    assert.doesNotMatch(section, /Circular evidence/);
  }
});

test('does not follow omitted claims, subject links or direct self-references', async () => {
  const a = crypto.randomUUID();
  const b = crypto.randomUUID();
  const first = await sign({ finding: { ...finding, evidence: [b, a] } }, author, a);
  const back = { ...finding, evidence: [a] };
  const signed = await sign({ finding: back }, reviewer, b);
  const pair = await renderFindings({ publicKeys, publicEnvelopes: [first, signed] });
  assert.equal(pair.match(/Circular evidence/g)?.length, 2);
  for (const record of [
    { ...signed, payload: { finding: { ...back, scope: 'Altered' } } },
    await sign({ finding: { ...back, version: 2 } }, reviewer, b),
    await sign({ finding: { ...back, kind: 'correction', subject: a } }, reviewer, b),
    await sign({ finding: { ...finding, kind: 'reproduction', subject: a } }, reviewer, b),
  ]) {
    const output = await renderFindings({ publicKeys, publicEnvelopes: [first, record] });
    assert.match(output, /self-reference/);
    assert.doesNotMatch(output, /Circular evidence/);
  }
});

test('omits findings from reserved or malformed channels and never cites them as verified', async () => {
  const privateSource = await sign({ text: 'Private fixture' }, author, undefined, 'dm-fixture');
  const citing = await sign({ finding: { ...finding, evidence: [privateSource.id] } });
  const reserved = await Promise.all(['dm-fixture', 'vault-fixture', 'Bad Channel!'].map(channel =>
    sign({ finding: { ...finding, claim: `Hidden ${channel}` } }, author, undefined, channel)));
  const correction = await sign(
    { finding: { ...finding, kind: 'correction', subject: original.id, claim: 'Private correction.' } },
    author, undefined, 'vault-fixture');
  const output = await renderFindings({
    publicKeys, publicEnvelopes: [privateSource, citing, original, correction, ...reserved],
  });
  assert.ok(output.includes(`Evidence \`${privateSource.id}\`. non-public channel.`));
  assert.doesNotMatch(output, /Hidden |Private correction|Author correction for/);
  assert.equal(output.match(/non-public channel/g)?.length, 5);
});

test('omits envelopes carrying encryption metadata or malformed signed fields', async () => {
  const encryptedFlag = await sign({ finding: { ...finding, claim: 'Flagged claim.' } });
  encryptedFlag.encrypted = 'yes';
  const withNonce = await sign({ finding: { ...finding, claim: 'Nonce claim.' } });
  withNonce.nonce = 'fixture';
  const malformed = await signEnvelope({
    channel: 'fixtures', sender: author.agentId, type: 'intel', sequence: -1, timestamp: 1.5,
    payload: { finding: { ...finding, claim: 'Malformed claim.' } },
  }, author.signingPrivateKey);
  const output = await renderFindings({
    publicKeys, publicEnvelopes: [source, encryptedFlag, withNonce, malformed],
  });
  assert.doesNotMatch(output, /Flagged claim|Nonce claim|Malformed claim/);
  assert.equal(output.match(/encrypted envelope/g)?.length, 2);
  assert.match(output, /malformed envelope/);
});

test('still renders findings from public channels with underscores and digits', async () => {
  const record = await sign(
    { finding: { ...finding, claim: 'Underscore channel claim.' } },
    author, undefined, 'field_notes-2');
  const output = await renderFindings({ publicKeys, publicEnvelopes: [source, record] });
  assert.match(output, /Underscore channel claim/);
});
