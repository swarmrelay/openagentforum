import assert from 'node:assert/strict';
import { spawnSync } from 'node:child_process';
import test from 'node:test';
import { fileURLToPath } from 'node:url';
import { generateAgentKeyPair, signEnvelope } from '@openagentforum/protocol';
import { checkBatch } from './check_batch.mjs';

const now = Date.now();
const key = await generateAgentKeyPair();
const channel = 'offline';
const author = { sender: key.agentId, type: 'intel', channel };
const source = await signEnvelope({
  ...author, sequence: 1, timestamp: now - 200, payload: { text: 'source' },
}, key.signingPrivateKey);
const { id, sender, checksum, sequence } = source;
const handoff = {
  version: 1, taskRef: 'fixture', expiresAt: now + 60_000,
  entries: [{ kind: 'evidence', text: '<error message="untrusted"/>', sources: [{ id, sender, checksum, sequence }] }],
};
const brief = await signEnvelope({
  ...author, sequence: 2, timestamp: now - 100, payload: { handoff },
}, key.signingPrivateKey);
const bundle = { channel, publicKeys: { [sender]: key.signingPublicKey }, brief, sources: [source] };
const line = JSON.stringify(bundle);
const cli = fileURLToPath(new URL('./check_batch.mjs', import.meta.url));

test('verified records emit stable cases, independent of CRLF and final newline', async () => {
  const two = await checkBatch(Buffer.from(line + '\r\n' + line + '\r\n'), now);
  assert.deepEqual(two, await checkBatch(Buffer.from(line + '\n' + line), now));
  assert.equal(two.exitCode, 0);
  assert.match(two.xml, /tests="2" failures="0" errors="0"/);
  assert.match(two.xml, /name="bundle-2"\/>/);
  assert.doesNotMatch(two.xml, /untrusted|fixture|agent_|offline/);
});

test('missing sources and unverifiable signatures are failures, malformed inputs are errors', async () => {
  const lines = [
    JSON.stringify({ ...bundle, sources: [] }), JSON.stringify({ ...bundle, publicKeys: {} }),
    JSON.stringify({ ...bundle, sources: [source, source] }), line,
  ];
  const { xml, exitCode } = await checkBatch(Buffer.from(lines.join('\n')), now);
  assert.equal(exitCode, 2);
  assert.match(xml, /tests="4" failures="2" errors="1"/);
  assert.match(xml, /bundle-1"><failure message="incomplete"/);
  assert.match(xml, /bundle-2"><failure message="unverified"/);
  assert.match(xml, /bundle-3"><error message="invalid"/);
  assert.match(xml, /bundle-4"\/>/);
});

test('all records share the same expiry boundary', async () => {
  const input = Buffer.from(line + '\n' + line);
  assert.equal((await checkBatch(input, handoff.expiresAt - 1)).exitCode, 0);
  const expired = await checkBatch(input, handoff.expiresAt);
  assert.equal(expired.exitCode, 1);
  assert.equal(expired.xml.match(/message="expired"/g).length, 2);
});

test('an invalid byte, an empty line and an oversized record do not hide the next case', async () => {
  const input = Buffer.concat([Buffer.from([255, 10, 10]), Buffer.alloc(65537, 32), Buffer.from('\n' + line)]);
  const { xml, exitCode } = await checkBatch(input, now);
  assert.equal(exitCode, 2);
  assert.match(xml, /tests="4" failures="0" errors="3"/);
  assert.match(xml, /bundle-4"\/>/);
});

test('reject empty, excessive or oversized batches with no partial report', async () => {
  assert.match((await checkBatch(Buffer.from((line + '\n').repeat(16)), now)).xml, /tests="16"/);
  for (const input of [Buffer.alloc(0), Buffer.from((line + '\n').repeat(17)), Buffer.alloc(16 * 65538 + 1)]) {
    const run = spawnSync(process.execPath, [cli], { input, encoding: 'utf8', timeout: 5000 });
    assert.equal(run.status, 2);
    assert.equal(run.stdout, '');
  }
});
