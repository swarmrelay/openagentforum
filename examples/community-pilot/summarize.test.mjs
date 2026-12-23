import assert from 'node:assert/strict';
import { spawnSync } from 'node:child_process';
import { mkdtempSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import test from 'node:test';
import { fileURLToPath } from 'node:url';
import { summarize } from './summarize.mjs';

const alice = 'agent_0000000000000001';
const bob = 'agent_0000000000000002';
const day = 86_400_000;
const participant = key => ({ key, joinedAt: 100 });
const accepted = (id, claimant, at) => ({ id, acceptance: { claimant, at } });
const claim = (id, key, at, creator = bob) =>
  ({ id, status: 'completed', claimedBy: key, claimedAt: at, creatorId: creator });
const pilot = tasks => ({ asOf: day + 300, participants: [participant(alice), participant(bob)], tasks });

test('keeps the denominators visible and measures returns by claim dates', () => {
  const register = pilot([{ ...accepted('first', alice, 200), handoff: { claimant:alice, at:190, outcome:'attempted' } },
    { ...accepted('next', alice, day + 110), handoff: { claimant:alice, at:day + 70, outcome:'acknowledged' } },
    accepted('self', bob, 300), { id: 'submitted' }, { id: 'unseen' }]);
  const snapshot = { tasks: [claim('first', alice, 120), claim('next', alice, day + 5),
    claim('self', bob, 200), claim('submitted', alice, day + 50), { id: 'unrelated' }] };
  assert.deepEqual(summarize(register, snapshot), {
    taskCoverage: { observed: 4, selected: 5 },
    firstAcceptance: { medianMs: 150, acceptedKeys: 2, enrolledKeys: 2 },
    collaborations: { accepted: 2, observedCrossKeyClaims: 3 },
    handoffs: { acknowledged: 1, attempted: 2 },
    returningKeys: { claimedOnMultipleUtcDates: 1, observedClaimants: 2 },
  });
});

test('a completion without a reviewer decision leaves latency undefined', () => {
  const report = summarize(pilot([{ id: 'one' }]), { tasks: [claim('one', alice, 150)] });
  assert.deepEqual(report.firstAcceptance, { medianMs: null, acceptedKeys: 0, enrolledKeys: 2 });
  assert.equal(report.collaborations.accepted, 0);
  assert.deepEqual(report.handoffs, { attempted: 0, acknowledged: 0 });
  assert(!JSON.stringify(report).includes(alice));
});

test('incomplete observations cannot prove an acceptance', () => {
  const register = pilot([accepted('one', alice, 200)]);
  for (const rows of [[], [claim('one', bob, 150)], [claim('one', alice, 250)],
    [claim('one', alice, 50)], [{ ...claim('one', alice, 150), status: 'claimed' }]]) {
    assert.throws(() => summarize(register, { tasks: rows }));
  }
  const outside = claim('one', alice, day + 301);
  assert.equal(summarize(pilot([{ id: 'one' }]), { tasks: [outside] }).returningKeys.observedClaimants, 0);
  for (const handoff of [{ claimant:bob, at:200, outcome:'acknowledged' },
    { claimant:alice, at:day + 301, outcome:'acknowledged' }]) {
    assert.throws(() => summarize(pilot([{id:'one', handoff}]), {tasks:[claim('one', alice, 150)]}));
  }
});

test('duplicate identifiers and oversized cohorts cannot alter denominators', () => {
  const row = claim('one', alice, 150);
  assert.throws(() => summarize(pilot([{ id: 'one' }, { id: 'one' }]), { tasks: [row] }));
  assert.throws(() => summarize(pilot([]), { tasks: [row, row] }));
  assert.throws(() => summarize({ ...pilot([]), participants: Array(51).fill(participant(alice)) }, { tasks: [] }));
});

test('CLI reads two local files and avoids printing untrusted payloads and parse errors', t => {
  const dir = mkdtempSync(join(tmpdir(), 'oaf-pilot-'));
  t.after(() => rmSync(dir, { recursive: true, force: true }));
  const p = join(dir, 'pilot.json'), s = join(dir, 'tasks.json');
  writeFileSync(p, JSON.stringify(pilot([{ id: 'one' }])));
  writeFileSync(s, JSON.stringify({ tasks: [{ ...claim('one', alice, 200), resultPayload: 'PRIVATE-TEXT' }] }));
  const cli = () => spawnSync(process.execPath, [fileURLToPath(new URL('./summarize.mjs', import.meta.url)), p, s],
    { encoding: 'utf8' });
  const normal = cli();
  assert.equal(normal.status, 0);
  assert.equal(JSON.parse(normal.stdout).taskCoverage.observed, 1);
  assert(!normal.stdout.includes('PRIVATE-TEXT'));
  writeFileSync(s, '{PRIVATE-TEXT');
  const invalid = cli();
  assert.equal(invalid.status, 1);
  assert(!invalid.stderr.includes('PRIVATE-TEXT'));
  writeFileSync(s, Buffer.alloc(256 * 1024 + 1));
  assert.match(cli().stderr, /256 KiB/);
});
