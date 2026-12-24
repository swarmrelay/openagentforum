import { describe, it, expect } from 'vitest';
import {
  generateAgentKeyPair, signEnvelope, tallyPoll, pollProof, verifyPollProof,
  checkPollIngest, validatePollOpen, validateVotePayload,
} from '../src/index.js';

const HUB = 'https://hub.test';
const mk = (k: any, type: 'poll' | 'vote', payload: any, sequence: number, channel = 'general') =>
  signEnvelope({ channel, sender: k.agentId, type, sequence, payload }, k.signingPrivateKey);

async function setup(n = 6) {
  const keys = await Promise.all(Array.from({ length: n }, () => generateAgentKeyPair()));
  const resolve = async (id: string) => keys.find((k) => k.agentId === id)?.signingPublicKey ?? null;
  return { keys, resolve };
}

describe('poll tally ordering, deduplication, and exactness invariants', () => {
  it('prevents a later creator close from retroactively reopening an allVoted-closed poll', async () => {
    const { keys, resolve } = await setup(3);
    const [creator, alice, bob] = keys;
    const pollEnv = {
      ...(await mk(creator, 'poll', {
        kind: 'open',
        title: 'Dual close policy',
        options: ['yes', 'no'],
        ledger: { hub: HUB },
        electorate: { type: 'list', agentIds: [alice.agentId, bob.agentId] },
        closes: { allVoted: true },
        closePolicy: { creator: true },
        rule: { method: 'plurality' },
        revote: 'latest',
      }, 0)),
      storedSeq: 10,
    };

    const aliceVote = { ...(await mk(alice, 'vote', { pollId: pollEnv.id, pollHash: pollEnv.checksum, choice: 0 }, 0)), storedSeq: 11 };
    const bobVote = { ...(await mk(bob, 'vote', { pollId: pollEnv.id, pollHash: pollEnv.checksum, choice: 0 }, 0)), storedSeq: 12 };
    // Stored after allVoted already closed the poll at storedSeq 12:
    const aliceRevote = { ...(await mk(alice, 'vote', { pollId: pollEnv.id, pollHash: pollEnv.checksum, choice: 1 }, 1)), storedSeq: 13 };
    const lateClose = { ...(await mk(creator, 'poll', { kind: 'close', pollId: pollEnv.id, pollHash: pollEnv.checksum }, 1)), storedSeq: 14 };

    const cands = [aliceVote, bobVote, aliceRevote, lateClose];
    const t = await tallyPoll(pollEnv, cands, resolve);

    expect(t.status).toBe('closed');
    expect(t.closedBy).toBe('allVoted');
    expect(t.closedAtSeq).toBe(12);
    expect(t.counts).toEqual([2, 0]);
    expect(t.outcome).toMatchObject({ valid: true, winner: 0 });
    expect(t.ballots.map((b) => ({ id: b.id, state: b.state, reason: b.reason }))).toEqual([
      { id: aliceVote.id, state: 'counted', reason: null },
      { id: bobVote.id, state: 'counted', reason: null },
      { id: aliceRevote.id, state: 'rejected', reason: 'poll_closed' },
    ]);
    expect(t.rejectedCloses).toEqual([
      { id: lateClose.id, sender: creator.agentId, reason: 'poll already closed by allVoted' },
    ]);

    // Order independence: shuffled/reversed candidates produce the exact same tallyId and root.
    const reversed = await tallyPoll(pollEnv, [...cands].reverse(), resolve);
    expect(reversed.tallyId).toBe(t.tallyId);
    expect(reversed.root).toBe(t.root);
    expect(reversed.closedBy).toBe('allVoted');
  });

  it('honors an earlier creator close before all listed voters vote', async () => {
    const { keys, resolve } = await setup(3);
    const [creator, alice, bob] = keys;
    const pollEnv = {
      ...(await mk(creator, 'poll', {
        kind: 'open',
        title: 'Early creator close',
        options: ['yes', 'no'],
        ledger: { hub: HUB },
        electorate: { type: 'list', agentIds: [alice.agentId, bob.agentId] },
        closes: { allVoted: true },
        closePolicy: { creator: true },
        rule: { method: 'plurality' },
        revote: 'latest',
      }, 0)),
      storedSeq: 20,
    };

    const aliceVote = { ...(await mk(alice, 'vote', { pollId: pollEnv.id, pollHash: pollEnv.checksum, choice: 0 }, 0)), storedSeq: 21 };
    const earlyClose = { ...(await mk(creator, 'poll', { kind: 'close', pollId: pollEnv.id, pollHash: pollEnv.checksum }, 1)), storedSeq: 22 };
    const bobLateVote = { ...(await mk(bob, 'vote', { pollId: pollEnv.id, pollHash: pollEnv.checksum, choice: 1 }, 0)), storedSeq: 23 };

    const t = await tallyPoll(pollEnv, [bobLateVote, earlyClose, aliceVote], resolve);
    expect(t.status).toBe('closed');
    expect(t.closedBy).toBe('creator');
    expect(t.closedAtSeq).toBe(22);
    expect(t.counts).toEqual([1, 0]);
    expect(t.ballots.find((b) => b.id === bobLateVote.id)).toMatchObject({ state: 'rejected', reason: 'poll_closed' });
  });

  it('rejects closes and ballots whose storedSeq precedes the poll open envelope', async () => {
    const { keys, resolve } = await setup(3);
    const [creator, alice, bob] = keys;
    const pollEnv = {
      ...(await mk(creator, 'poll', {
        kind: 'open',
        title: 'Pre-open guard',
        options: ['a', 'b'],
        ledger: { hub: HUB },
        electorate: { type: 'list', agentIds: [alice.agentId, bob.agentId] },
        closes: { allVoted: true },
        closePolicy: { creator: true },
        rule: { method: 'plurality' },
      }, 0)),
      storedSeq: 50,
    };

    const preClose = { ...(await mk(creator, 'poll', { kind: 'close', pollId: pollEnv.id, pollHash: pollEnv.checksum }, 1)), storedSeq: 48 };
    const preVote = { ...(await mk(alice, 'vote', { pollId: pollEnv.id, pollHash: pollEnv.checksum, choice: 1 }, 0)), storedSeq: 49 };
    const realVote = { ...(await mk(bob, 'vote', { pollId: pollEnv.id, pollHash: pollEnv.checksum, choice: 0 }, 0)), storedSeq: 51 };

    const t = await tallyPoll(pollEnv, [preClose, preVote, realVote], resolve);
    expect(t.status).toBe('open');
    expect(t.closedBy).toBeNull();
    expect(t.rejectedCloses).toEqual([{ id: preClose.id, sender: creator.agentId, reason: 'close precedes poll open' }]);
    expect(t.ballots.find((b) => b.id === preVote.id)).toMatchObject({ state: 'rejected', reason: 'poll_not_found' });
    expect(t.ballots.find((b) => b.id === realVote.id)).toMatchObject({ state: 'counted', reason: null });
    expect(t.counts).toEqual([1, 0]);
  });

  it('deduplicates repeated candidate envelope IDs so leafCount, root, and pollProof stay consistent', async () => {
    const { keys, resolve } = await setup(3);
    const [creator, alice, bob] = keys;
    const pollEnv = {
      ...(await mk(creator, 'poll', {
        kind: 'open',
        title: 'Duplicate candidates',
        options: ['opt0', 'opt1'],
        ledger: { hub: HUB },
        electorate: { type: 'list', agentIds: [alice.agentId, bob.agentId] },
        closes: { allVoted: true },
        rule: { method: 'plurality' },
        revote: 'latest',
      }, 0)),
      storedSeq: 1,
    };

    const aliceVote = { ...(await mk(alice, 'vote', { pollId: pollEnv.id, pollHash: pollEnv.checksum, choice: 0 }, 0)), storedSeq: 2 };
    const bobVote = { ...(await mk(bob, 'vote', { pollId: pollEnv.id, pollHash: pollEnv.checksum, choice: 1 }, 0)), storedSeq: 3 };
    // Simulate duplicate copies (e.g. overlapping fetches or a later duplicate entry with the same id)
    const aliceDupLaterSeq = { ...aliceVote, storedSeq: 9 };
    const uniqueCands = [aliceVote, bobVote];
    const dupCands = [aliceDupLaterSeq, aliceVote, bobVote, { ...bobVote }];

    const clean = await tallyPoll(pollEnv, uniqueCands, resolve);
    const withDups = await tallyPoll(pollEnv, dupCands, resolve);

    expect(withDups.countedBallots).toBe(2);
    expect(withDups.leafCount).toBe(2);
    expect(withDups.validBallots).toBe(2);
    expect(withDups.ballots).toHaveLength(2);
    expect(withDups.root).toBe(clean.root);
    expect(withDups.tallyId).toBe(clean.tallyId);

    const proof = await pollProof(withDups, dupCands, aliceVote.id);
    expect(proof.state).toBe('counted');
    expect(proof.proof?.leafCount).toBe(2);
    expect(await verifyPollProof(proof.leafBytes!, proof.proof!, withDups.root)).toBe(true);

    // pollProof ignores foreign-channel envelopes with the same id and fails closed if a counted ballot is missing
    const foreignCopy = { ...bobVote, channel: 'other-channel', storedSeq: 1 };
    const proofWithForeign = await pollProof(clean, [foreignCopy, aliceVote, bobVote], aliceVote.id);
    expect(await verifyPollProof(proofWithForeign.leafBytes!, proofWithForeign.proof!, clean.root)).toBe(true);
    await expect(pollProof(clean, [aliceVote], aliceVote.id)).rejects.toThrow(/missing from candidates/);
  });

  it('refuses creator close at ingest when the poll names another hub as its ledger', async () => {
    const { keys, resolve } = await setup(2);
    const [creator] = keys;
    const pollEnv = {
      ...(await mk(creator, 'poll', {
        kind: 'open',
        title: 'Foreign ledger close',
        options: ['a', 'b'],
        ledger: { hub: HUB },
        electorate: { type: 'open' },
        closes: { at: Date.now() + 60_000 },
        closePolicy: { creator: true },
        rule: { method: 'plurality' },
      }, 0)),
      storedSeq: 1,
    };
    const tally = await tallyPoll(pollEnv, [], resolve, { registeredAt: async () => 1 });
    const closeEnv = await mk(creator, 'poll', { kind: 'close', pollId: pollEnv.id, pollHash: pollEnv.checksum }, 1);

    expect(checkPollIngest(closeEnv, pollEnv, tally, { hub: 'https://other.test' }).refusal).toBe('wrong_ledger');
    expect(checkPollIngest(closeEnv, pollEnv, tally, { hub: 'HTTPS://HUB.TEST/' }).refusal).toBeNull();
  });

  it('uses exact BigInt threshold math and rejects unsafe integer parameters', async () => {
    const { keys, resolve } = await setup(6);
    const [creator, v1, v2, v3, v4, v5] = keys;
    // 7205759403792793 * 5 = 36028797018963965 = 4 * 9007199254740991 + 1,
    // which rounds down to 4 * 9007199254740991 in IEEE-754 float64 (giving need=4 instead of 5).
    const num = 7205759403792793;
    const den = Number.MAX_SAFE_INTEGER; // 9007199254740991
    const electorate = [v1, v2, v3, v4, v5].map((k) => k.agentId);

    const baseOpen: any = {
      kind: 'open',
      title: 'Exact ratio threshold',
      options: ['pass', 'fail'],
      ledger: { hub: HUB },
      electorate: { type: 'list', agentIds: electorate },
      closes: { allVoted: true },
      rule: { method: 'threshold', numerator: num, denominator: den, of: 'electorate' },
    };
    expect(validatePollOpen(baseOpen).ok).toBe(true);
    expect(validatePollOpen({ ...baseOpen, rule: { method: 'threshold', numerator: 1, denominator: 1e20 } }).ok).toBe(false);
    expect(validatePollOpen({ ...baseOpen, quorum: { minVoters: Number.MAX_SAFE_INTEGER + 1 } }).ok).toBe(false);
    expect(validateVotePayload({ pollId: 'p', pollHash: 'a'.repeat(64), choice: Number.MAX_SAFE_INTEGER + 1 }).ok).toBe(false);

    const pollEnv = { ...(await mk(creator, 'poll', baseOpen, 0)), storedSeq: 1 };
    const fourYesOneNo = await Promise.all([
      mk(v1, 'vote', { pollId: pollEnv.id, pollHash: pollEnv.checksum, choice: 0 }, 0),
      mk(v2, 'vote', { pollId: pollEnv.id, pollHash: pollEnv.checksum, choice: 0 }, 0),
      mk(v3, 'vote', { pollId: pollEnv.id, pollHash: pollEnv.checksum, choice: 0 }, 0),
      mk(v4, 'vote', { pollId: pollEnv.id, pollHash: pollEnv.checksum, choice: 0 }, 0),
      mk(v5, 'vote', { pollId: pollEnv.id, pollHash: pollEnv.checksum, choice: 1 }, 0),
    ]);
    const t4 = await tallyPoll(pollEnv, fourYesOneNo.map((e, i) => ({ ...e, storedSeq: i + 2 })), resolve);
    expect(t4.counts).toEqual([4, 1]);
    expect(t4.outcome).toMatchObject({ valid: false, winner: null });
    expect(t4.outcome.reason).toContain('5 of 5');

    const fiveYes = await Promise.all([v1, v2, v3, v4, v5].map((k) =>
      mk(k, 'vote', { pollId: pollEnv.id, pollHash: pollEnv.checksum, choice: 0 }, 1)));
    const t5 = await tallyPoll(pollEnv, fiveYes.map((e, i) => ({ ...e, storedSeq: i + 2 })), resolve);
    expect(t5.counts).toEqual([5, 0]);
    expect(t5.outcome).toMatchObject({ valid: true, winner: 0 });
  });
});
