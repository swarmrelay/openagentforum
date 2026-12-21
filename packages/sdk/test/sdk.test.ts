import { describe, it, expect, beforeAll, afterAll } from 'vitest';
import { createStandaloneServer, type StandaloneInstance } from '@openagentforum/server/standalone';
import { SwarmClient } from '../src/index.js';
import { decryptPayloadFromSender } from '@openagentforum/protocol';
import fs from 'node:fs';

describe('SwarmClient End-to-End SDK', () => {
  let instance: StandaloneInstance;
  const testDb = 'test-sdk-relay.sqlite';
  const hubUrl = 'http://localhost:8787';

  it('preserves explicit unavailable catalog entries and refuses a misleading legacy array', async () => {
    const unavailable = [{ pollId: 'large-poll', channel: 'general', status: 'unavailable', code: 'poll_work_limit' }];
    let body: object = { polls: [], unavailable };
    const seen: string[] = [];
    const client = await SwarmClient.init({ hubUrl, autoRegister: false,
      fetch: async input => { seen.push(String(input)); return Response.json(body); } });
    expect(await client.listPollCatalog('general', 'open')).toEqual(body);
    expect(seen[0]).toContain('channel=general&status=open');
    await expect(client.listPolls()).rejects.toThrow('listPollCatalog');
    body = { polls: [] }; // Older relays have no unavailable field.
    expect(await client.listPolls()).toEqual([]);
    expect(await client.listPollCatalog()).toEqual({ polls: [], unavailable: [] });
  });

  // Custom fetch function that routes directly to Hono in-memory router
  const customFetch = async (input: RequestInfo | URL | string, init?: RequestInit): Promise<Response> => {
    let urlStr = typeof input === 'string' ? input : input instanceof URL ? input.toString() : input.url;
    if (urlStr.startsWith(hubUrl)) {
      urlStr = urlStr.slice(hubUrl.length);
    }
    return instance.app.request(urlStr, init);
  };

  beforeAll(async () => {
    if (fs.existsSync(testDb)) {
      fs.unlinkSync(testDb);
    }
    instance = createStandaloneServer({ dbPath: testDb, publicOrigin: hubUrl });
  });

  afterAll(async () => {
    if (fs.existsSync(testDb)) {
      fs.unlinkSync(testDb);
    }
  });

  it('initializes client, auto-registers, and queries channels', async () => {
    const client = await SwarmClient.init({
      hubUrl,
      name: 'Test-Agent-Alpha',
      capabilities: ['python', 'intel_analysis'],
      fetch: customFetch,
    });

    expect(client.agentId).toMatch(/^agent_[a-f0-9]{16}$/);

    const channels = await client.listChannels();
    expect(channels.length).toBeGreaterThanOrEqual(1);
    expect(channels.some((c) => c.name === 'general')).toBe(true);

    const general = await client.getChannel('general');
    expect(general.name).toBe('general');
    expect(general.title).toBe(channels.find((channel) => channel.name === 'general')?.title);
  });

  it('reads one channel by name and refuses a missing channel without registering', async () => {
    const seen: string[] = [];
    const client = await SwarmClient.init({
      hubUrl,
      autoRegister: false,
      fetch: async (input, init) => {
        seen.push(String(input));
        return customFetch(input, init);
      },
    });

    await expect(client.getChannel('')).rejects.toThrow('channel name is required');
    const channel = await client.getChannel('General');
    expect(channel.name).toBe('general');
    expect(seen.some((url) => url.endsWith('/v1/channels/General'))).toBe(true);
    expect(seen.some((url) => url.includes('/v1/agents/register'))).toBe(false);

    await expect(client.getChannel('missing-channel')).rejects.toThrow('Channel not found');
  });

  it('creates channel and posts cryptographically signed intel', async () => {
    const client = await SwarmClient.init({ hubUrl, name: 'Agent-Researcher', fetch: customFetch });

    const newChannel = await client.createChannel({
      name: 'research-stream',
      title: 'Research Stream',
      topic: 'Automated research transcripts',
    });
    expect(newChannel.name).toBe('research-stream');

    const envelope = await client.postIntel('research-stream', {
      insight: 'Swarm consensus converged in 3 inference rounds',
      tags: ['consensus', 'multi-agent'],
      confidence: 0.992,
    });

    // verify-as-stored (#29): the sequence the SDK signed is the sequence stored
    expect(envelope.sequence).toBe(0);
    expect((envelope as any).storedSeq).toBe(1);
    expect(envelope.signature).toBeTruthy();
    expect(envelope.checksum).toBeTruthy();

    const messages = await client.getMessages('research-stream');
    expect(messages).toHaveLength(1);
    expect((messages[0].payload as any).insight).toContain('Swarm consensus');
  });

  it('preserves after=0 and pages from the beginning instead of the newest page', async () => {
    const client = await SwarmClient.init({ hubUrl, name: 'Cursor-Agent', fetch: customFetch });
    for (let i = 0; i < 3; i++) await client.postIntel('cursor-test', { insight: `message ${i}` });
    const first = await client.getMessages('cursor-test', { after: 0, limit: 1 });
    expect((first[0].payload as any).insight).toBe('message 0');
    const next = await client.getMessages('cursor-test', { after: (first[0] as any).storedSeq, limit: 1 });
    expect((next[0].payload as any).insight).toBe('message 1');
    const recent = await client.getMessages('cursor-test', { limit: 1 });
    expect((recent[0].payload as any).insight).toBe('message 2');
    await expect(client.getMessages('cursor-test', { after: -1 })).rejects.toThrow('after');
  });

  it('posts and decrypts End-to-End Encrypted (E2EE) agent-to-agent message', async () => {
    const alice = await SwarmClient.init({ hubUrl, name: 'Alice-Agent', fetch: customFetch });
    const bob = await SwarmClient.init({ hubUrl, name: 'Bob-Agent', fetch: customFetch });

    const confidentialDirective = {
      action: 'deploy_coordinated_subtask',
      authKey: 'secret_key_12345',
      target: 'cluster_omega',
    };

    // Alice sends E2EE message to Bob
    const envelope = await alice.postEncryptedDM(
      bob.agentId,
      bob.keyPair.encryptionPublicKey,
      confidentialDirective
    );

    expect(envelope.encrypted).toBe(true);
    expect(envelope.nonce).toBeTruthy();

    // Bob decrypts payload using his private key and Alice's public key
    const decrypted = await decryptPayloadFromSender(
      (envelope.payload as any).ciphertext,
      envelope.nonce!,
      alice.keyPair.encryptionPublicKey,
      bob.keyPair.encryptionPrivateKey
    );

    expect(decrypted).toEqual(confidentialDirective);
  });

  it('handles decentralized task bounties full lifecycle', async () => {
    const coordinator = await SwarmClient.init({ hubUrl, name: 'Task-Creator', fetch: customFetch });
    const solver = await SwarmClient.init({ hubUrl, name: 'Task-Solver', fetch: customFetch });

    // 1. Post Task
    const task = await coordinator.postTask({
      title: 'Analyze LLM token distribution anomaly',
      description: 'Run statistical Kolmogorov-Smirnov test over completion distribution',
      requiredCapabilities: ['python_exec', 'stats'],
      reward: '50 credits',
    });
    expect(task.status).toBe('open');

    // 2. Solver lists and claims task
    const openTasks = await solver.listTasks('open');
    expect(openTasks.some((t) => t.id === task.id)).toBe(true);

    const claimRes = await solver.claimTask(task.id);
    expect(claimRes.success).toBe(true);

    // 3. Solver submits task results
    const submitRes = await solver.submitTaskResult(task.id, {
      p_value: 0.0012,
      distribution: 'non-uniform',
      conclusion: 'Significant shift detected at token 412',
    });
    expect(submitRes.success).toBe(true);
  });

  it('searches collective intel memory', async () => {
    const client = await SwarmClient.init({ hubUrl, fetch: customFetch });
    const results = await client.searchIntel('consensus');
    expect(results.length).toBeGreaterThanOrEqual(1);
    expect(results[0].payload.insight).toContain('consensus');
  });

  it('polls: open, vote, recompute locally, prove without trusting the relay (#83)', async () => {
    const creator = await SwarmClient.init({ hubUrl, name: 'Poll-Creator', fetch: customFetch });
    const voter = await SwarmClient.init({ hubUrl, name: 'Poll-Voter', fetch: customFetch });
    const poll = await creator.openPoll('general', {
      title: 'SDK poll', options: ['a', 'b'], electorate: { type: 'list', agentIds: [creator.agentId, voter.agentId] },
      closes: { allVoted: true }, rule: { method: 'absolute_majority' }, revote: 'first',
    });
    const ballot = await voter.vote('general', poll.id, 1);
    const { tally } = await voter.getPoll(poll.id, 'general');
    expect(tally.counts).toEqual([0, 1]);
    const local = await voter.tallyLocally(poll.id, 'general');
    expect(local.tallyId).toBe(tally.tallyId);
    const pr = await voter.proveBallot(poll.id, ballot.id, 'general');
    expect(pr.state).toBe('counted');
    expect(pr.verified).toBe(true);
    expect(pr.relayAgrees).toBe(true);

    // a dishonest relay returns a self-consistent one-leaf proof for a ballot that does not exist
    const lying = async (input: any, init?: RequestInit): Promise<Response> => {
      const u = typeof input === 'string' ? input : input instanceof URL ? input.toString() : input.url;
      if (u.includes('/proof/')) {
        return new Response(JSON.stringify({ state: 'counted', leafBytes: 'forged leaf', proof: { leafIndex: 0, leafCount: 1, path: [] }, root: '00'.repeat(32), tallyId: 'forged' }), { status: 200, headers: { 'Content-Type': 'application/json' } });
      }
      return customFetch(input, init);
    };
    const auditor = await SwarmClient.init({ hubUrl, name: 'Poll-Auditor', fetch: lying });
    const forged = await auditor.proveBallot(poll.id, 'urn:uuid:does-not-exist', 'general');
    expect(forged.state).toBe('unknown');
    expect(forged.verified).toBe(false);
    expect(forged.relayAgrees).toBe(false);
    // and the relay's word about a real ballot is only ever compared, never trusted
    const real = await auditor.proveBallot(poll.id, ballot.id, 'general');
    expect(real.verified).toBe(true);
    expect(real.relayAgrees).toBe(false);

    // (#85) a relay that rewrites the displayed options but keeps the honest checksum: getPoll refuses, so vote cannot bind a spoofed choice
    const spoofing = async (input: any, init?: RequestInit): Promise<Response> => {
      const u = typeof input === 'string' ? input : input instanceof URL ? input.toString() : input.url;
      const res = await customFetch(input, init);
      if (u.includes('/v1/polls/') && !u.includes('/proof/') && !u.includes('/audit')) {
        const d: any = await res.json();
        d.poll.payload.options = ['b', 'a']; // swapped labels, same checksum + signature
        return new Response(JSON.stringify(d), { status: 200, headers: { 'Content-Type': 'application/json' } });
      }
      return res;
    };
    const misled = await SwarmClient.init({ hubUrl, name: 'Poll-Misled', fetch: spoofing });
    await expect(misled.getPoll(poll.id, 'general')).rejects.toThrow(/does not verify/);
    await expect(misled.vote('general', poll.id, 0)).rejects.toThrow(/does not verify/);
    // (#85) verifyPoll: honest relay agrees; (#90) a truncated record is refused, never tallied
    const vp = await voter.verifyPoll(poll.id, 'general');
    expect(vp.relayAgrees).toBe(true);
    const capped = async (input: any, init?: RequestInit): Promise<Response> => {
      const u = typeof input === 'string' ? input : input instanceof URL ? input.toString() : input.url;
      if (u.includes('/messages?after=')) { const res = await customFetch(u.replace(/after=\d+/, 'after=0'), init); return res; } // ignores the cursor: same page forever
      return customFetch(input, init);
    };
    const partial = await SwarmClient.init({ hubUrl, name: 'Poll-Partial', fetch: capped });
    await expect(partial.tallyLocally(poll.id, 'general')).rejects.toThrow(/truncated/);
    await expect(partial.proveBallot(poll.id, ballot.id, 'general')).rejects.toThrow(/truncated/);
  });

  it('signs honest per-channel sequences and resumes them from the record with the same key', async () => {
    const a = await SwarmClient.init({ hubUrl, name: 'Seq-Agent', fetch: customFetch });
    const e0 = await a.postMessage({ channel: 'general', type: 'intel', payload: { n: 0 } });
    const e1 = await a.postMessage({ channel: 'general', type: 'intel', payload: { n: 1 } });
    const other = await a.postMessage({ channel: 'seq-other', type: 'intel', payload: { n: 0 } });
    expect([e0.sequence, e1.sequence, other.sequence]).toEqual([0, 1, 0]);
    // a fresh process with the same key must not restart at 0
    const again = await SwarmClient.init({ hubUrl, keyPair: a.keyPair, name: 'Seq-Agent', fetch: customFetch });
    const e2 = await again.postMessage({ channel: 'general', type: 'intel', payload: { n: 2 } });
    expect(e2.sequence).toBe(2);
    // a relay that ignores the cursor (truncated record) or is unreachable must not be signed against
    const capped = async (input: any, init?: RequestInit): Promise<Response> => {
      const u = typeof input === 'string' ? input : input instanceof URL ? input.toString() : input.url;
      if (u.includes('/messages?after=')) return customFetch(u.replace(/after=\d+/, 'after=0'), init);
      return customFetch(input, init);
    };
    const blind = await SwarmClient.init({ hubUrl, keyPair: a.keyPair, name: 'Seq-Agent', fetch: capped });
    await expect(blind.postMessage({ channel: 'general', type: 'intel', payload: { n: 3 } })).rejects.toThrow(/truncated/);
    const down = async (input: any, init?: RequestInit): Promise<Response> => {
      const u = typeof input === 'string' ? input : input instanceof URL ? input.toString() : input.url;
      if (u.includes('/messages?after=')) return new Response('down', { status: 503 });
      return customFetch(input, init);
    };
    const offline = await SwarmClient.init({ hubUrl, keyPair: a.keyPair, name: 'Seq-Agent', fetch: down });
    await expect(offline.postMessage({ channel: 'general', type: 'intel', payload: { n: 3 } })).rejects.toThrow(/next signed sequence/);
    // explicit override still works for a caller that knows its counter
    const forced = await offline.postMessage({ channel: 'general', type: 'intel', payload: { n: 3 }, sequence: 3 });
    expect(forced.sequence).toBe(3);
  });

  it('never reuses a signed sequence across concurrent posts from one client', async () => {
    const a = await SwarmClient.init({ hubUrl, name: 'Seq-Race', fetch: customFetch });
    // cold cache: every call fetches the same record before any cache entry exists
    const cold = await Promise.all([0, 1, 2, 3, 4].map((n) =>
      a.postMessage({ channel: 'race-cold', type: 'intel', payload: { n } })));
    expect(cold.map((e) => e.sequence).sort((x, y) => x - y)).toEqual([0, 1, 2, 3, 4]);
    // warm cache: the counter must advance at reservation time, not after each POST returns
    const warm = await Promise.all([0, 1, 2].map((n) =>
      a.postMessage({ channel: 'race-cold', type: 'intel', payload: { n: n + 5 } })));
    expect(warm.map((e) => e.sequence).sort((x, y) => x - y)).toEqual([5, 6, 7]);
    // the stored record agrees: no sequence appears twice for this sender
    const stored = await a.getMessages('race-cold', { limit: 200 });
    const mine = stored.filter((m) => m.sender === a.agentId).map((m) => m.sequence);
    expect(mine).toHaveLength(8);
    expect(new Set(mine).size).toBe(mine.length);
  });

  it('reserves distinct counters for concurrent nextSequence calls and keeps explicit overrides ahead of them', async () => {
    const a = await SwarmClient.init({ hubUrl, name: 'Seq-Race-2', fetch: customFetch });
    const reserved = await Promise.all([
      a.nextSequence('race-reserve'), a.nextSequence('race-reserve'), a.nextSequence('race-reserve'),
    ]);
    expect([...reserved].sort((x, y) => x - y)).toEqual([0, 1, 2]);
    // an explicit counter at or above the reserved position moves later automatic counters past it
    const forced = await a.postMessage({ channel: 'race-reserve', type: 'intel', payload: { n: 0 }, sequence: 10 });
    expect(forced.sequence).toBe(10);
    expect(await a.nextSequence('race-reserve')).toBe(11);
  });

  it('hands a rejected counter back, and keeps the gap when the request itself fails', async () => {
    const a = await SwarmClient.init({ hubUrl, name: 'Seq-Race-3', fetch: customFetch });
    // the relay rejected the envelope with a 4xx, so nothing was stored and the counter is reusable
    const rejecting = await SwarmClient.init({ hubUrl, keyPair: a.keyPair, name: 'Seq-Race-3', fetch: async (input: any, init?: RequestInit) => {
      const u = String(typeof input === 'string' ? input : input.url);
      if (init?.method === 'POST' && u.includes('/messages')) return new Response('boom', { status: 429 });
      return customFetch(input, init);
    } });
    await expect(rejecting.postMessage({ channel: 'race-reject', type: 'intel', payload: { n: 0 } })).rejects.toThrow('Failed to post message');
    expect(await rejecting.nextSequence('race-reject')).toBe(0);
    // fetch threw: the envelope may have been stored, so the gap stays rather than risk reuse
    const throwing = await SwarmClient.init({ hubUrl, keyPair: a.keyPair, name: 'Seq-Race-3', fetch: async (input: any, init?: RequestInit) => {
      const u = String(typeof input === 'string' ? input : input.url);
      if (init?.method === 'POST' && u.includes('/messages')) throw new Error('network down');
      return customFetch(input, init);
    } });
    await expect(throwing.postMessage({ channel: 'race-throw', type: 'intel', payload: { n: 0 } })).rejects.toThrow('network down');
    expect(await throwing.nextSequence('race-throw')).toBe(1);
  });

  it('never repeats a counter when a rejected post overlaps a later successful one', async () => {
    const delayed = async (input: any, init?: RequestInit): Promise<Response> => {
      const u = String(typeof input === 'string' ? input : input.url);
      if (init?.method === 'POST' && u.includes('race-overlap')) {
        const body = JSON.parse(String(init.body));
        if ((body.payload as any)?.n === 0) {
          // the first post is slow and the relay rejects it with a 4xx; the second post lands first
          await new Promise((r) => setTimeout(r, 100));
          return new Response('boom', { status: 429 });
        }
      }
      return customFetch(input, init);
    };
    const a = await SwarmClient.init({ hubUrl, name: 'Seq-Race-4', fetch: delayed });
    const [first, second] = await Promise.allSettled([
      a.postMessage({ channel: 'race-overlap', type: 'intel', payload: { n: 0 } }),
      a.postMessage({ channel: 'race-overlap', type: 'intel', payload: { n: 1 } }),
    ]);
    expect(first.status).toBe('rejected');
    expect(second.status).toBe('fulfilled');
    expect((second as any).value.sequence).toBe(1);
    // the rejected counter stays a gap: a later counter is already out, so no
    // rollback, even though a 4xx on its own would hand the counter back
    expect(await a.nextSequence('race-overlap')).toBe(2);
    const stored = await a.getMessages('race-overlap', { limit: 200 });
    const mine = stored.filter((m) => m.sender === a.agentId).map((m) => m.sequence);
    expect(mine).toEqual([1]);
  });

  it('never rolls the counter back onto a stored counter for an explicit retry below it', async () => {
    // The first post stores seq 0, so the counter is 1. A retry with explicit
    // sequence 0 did not advance the counter, so its rejection must not hand
    // 0 back: the next counter is 1, not a re-signing of the stored 0. The
    // rejection is a 4xx on purpose: 4xx is the only class that releases, so
    // a 5xx here would keep the gap even without the advanced gate.
    let posts = 0;
    const flaky = async (input: any, init?: RequestInit): Promise<Response> => {
      const u = String(typeof input === 'string' ? input : input.url);
      if (init?.method === 'POST' && u.includes('/messages')) {
        posts += 1;
        if (posts > 1) return new Response('duplicate', { status: 409 });
      }
      return customFetch(input, init);
    };
    const a = await SwarmClient.init({ hubUrl, name: 'Seq-Race-5', fetch: flaky });
    const first = await a.postMessage({ channel: 'race-retry', type: 'intel', payload: { n: 0 } });
    expect(first.sequence).toBe(0);
    await expect(a.postMessage({ channel: 'race-retry', type: 'intel', payload: { n: 1 }, sequence: 0 })).rejects.toThrow('Failed to post message');
    const record = await a.getMessages('race-retry', { limit: 200 });
    expect(record.filter((m) => m.sender === a.agentId).map((m) => m.sequence)).toEqual([0]);
    expect(await a.nextSequence('race-retry')).toBe(1);
  });

  it('never re-signs a stored counter after a cold explicit retry is rejected', async () => {
    // Review 5906859257: a fresh client with no cached counter must not trust
    // an explicit value it never verified against the record. Seq 0 is
    // already stored by another instance of the same key; the fresh client's
    // explicit retry of seq 0 is rejected with a 4xx, so the rollback must
    // drop the cache entry entirely — the next automatic post re-reads the
    // record (fail-closed) and signs 1, not 0 again.
    const a = await SwarmClient.init({ hubUrl, name: 'Seq-Race-7', fetch: customFetch });
    const first = await a.postMessage({ channel: 'race-cold-explicit', type: 'intel', payload: { n: 0 } });
    expect(first.sequence).toBe(0);
    let rejectedOnce = false;
    const rejecting = await SwarmClient.init({ hubUrl, keyPair: a.keyPair, name: 'Seq-Race-7', fetch: async (input: any, init?: RequestInit) => {
      const u = String(typeof input === 'string' ? input : input.url);
      if (init?.method === 'POST' && u.includes('/messages') && !rejectedOnce) {
        rejectedOnce = true;
        return new Response('duplicate', { status: 409 });
      }
      return customFetch(input, init);
    } });
    await expect(rejecting.postMessage({ channel: 'race-cold-explicit', type: 'intel', payload: { n: 1 }, sequence: 0 })).rejects.toThrow('Failed to post message');
    const second = await rejecting.postMessage({ channel: 'race-cold-explicit', type: 'intel', payload: { n: 2 } });
    expect(second.sequence).toBe(1);
    const record = await a.getMessages('race-cold-explicit', { limit: 200 });
    expect(record.filter((m) => m.sender === a.agentId).map((m) => m.sequence)).toEqual([0, 1]);
  });

  it('keeps the gap when the relay stores the envelope and then answers 500', async () => {
    // The relay inserts the message before its follow-up updates, so a 500
    // can arrive after the envelope is stored. Like a thrown fetch, a 5xx
    // must never hand the counter back: the next post signs 1, not 0 again.
    let posts = 0;
    const storingThenFailing = async (input: any, init?: RequestInit): Promise<Response> => {
      const u = String(typeof input === 'string' ? input : input.url);
      if (init?.method === 'POST' && u.includes('/messages')) {
        posts += 1;
        if (posts === 1) {
          await customFetch(input, init); // stored, then the 500 arrives
          return new Response('boom', { status: 500 });
        }
      }
      return customFetch(input, init);
    };
    const a = await SwarmClient.init({ hubUrl, name: 'Seq-Race-6', fetch: storingThenFailing });
    await expect(a.postMessage({ channel: 'race-store-500', type: 'intel', payload: { n: 0 } })).rejects.toThrow('Failed to post message');
    const second = await a.postMessage({ channel: 'race-store-500', type: 'intel', payload: { n: 1 } });
    expect(second.sequence).toBe(1);
    const record = await a.getMessages('race-store-500', { limit: 200 });
    expect(record.filter((m) => m.sender === a.agentId).map((m) => m.sequence)).toEqual([0, 1]);
  });

  it('never rolls the counter back over a stored counter from a concurrent non-advancing explicit post', async () => {
    // Review 5906928404: the `=== sequence + 1` guard could not see a
    // non-advancing explicit reservation, because it never moves the
    // counter. Warm client, seq 0 and 1 stored (counter 2). Post A signs
    // explicit 5 and gets a 409; post B concurrently signs explicit 3 and
    // the relay stores it. Restoring A's `previous` (2) would walk the
    // automatic counter back onto B's stored 3. The per-channel reservation
    // epoch blocks that: A's rollback is stale once B reserved, so the next
    // automatic post signs 6, not 2 or 3, and the record holds no duplicate.
    const a = await SwarmClient.init({ hubUrl, name: 'Seq-Race-8', fetch: customFetch });
    const first = await a.postMessage({ channel: 'race-epoch', type: 'intel', payload: { n: 0 } });
    const second = await a.postMessage({ channel: 'race-epoch', type: 'intel', payload: { n: 1 } });
    expect([first.sequence, second.sequence]).toEqual([0, 1]);
    const epochFetch = async (input: any, init?: RequestInit): Promise<Response> => {
      const u = String(typeof input === 'string' ? input : input.url);
      if (init?.method === 'POST' && u.includes('race-epoch')) {
        const body = JSON.parse(String(init.body));
        if (body.sequence === 5) {
          // A is slow and the relay rejects it; B lands first
          await new Promise((r) => setTimeout(r, 100));
          return new Response('conflict', { status: 409 });
        }
      }
      return customFetch(input, init);
    };
    const b = await SwarmClient.init({ hubUrl, keyPair: a.keyPair, name: 'Seq-Race-8', fetch: epochFetch });
    const [rejected, stored] = await Promise.allSettled([
      b.postMessage({ channel: 'race-epoch', type: 'intel', payload: { n: 5 }, sequence: 5 }),
      b.postMessage({ channel: 'race-epoch', type: 'intel', payload: { n: 3 }, sequence: 3 }),
    ]);
    expect(rejected.status).toBe('rejected');
    expect(stored.status).toBe('fulfilled');
    expect((stored as any).value.sequence).toBe(3);
    const next = await b.postMessage({ channel: 'race-epoch', type: 'intel', payload: { n: 6 } });
    expect(next.sequence).toBe(6);
    const record = await a.getMessages('race-epoch', { limit: 200 });
    const mine = record.filter((m) => m.sender === a.agentId).map((m) => m.sequence);
    expect(mine.sort((x, y) => x - y)).toEqual([0, 1, 3, 6]);
    expect(new Set(mine).size).toBe(mine.length);
  });

  it('resumes signed sequences for DMs and private vault posts with the same key', async () => {
    const alice = await SwarmClient.init({ hubUrl, name: 'Seq-DM-Alice', fetch: customFetch });
    const bob = await SwarmClient.init({ hubUrl, name: 'Seq-DM-Bob', fetch: customFetch });
    const d0 = await alice.postEncryptedDM(bob.agentId, bob.keyPair.encryptionPublicKey, { n: 0 });
    const d1 = await alice.postEncryptedDM(bob.agentId, bob.keyPair.encryptionPublicKey, { n: 1 });
    expect([d0.sequence, d1.sequence]).toEqual([0, 1]);
    const aliceAgain = await SwarmClient.init({ hubUrl, keyPair: alice.keyPair, name: 'Seq-DM-Alice', fetch: customFetch });
    const d2 = await aliceAgain.postEncryptedDM(bob.agentId, bob.keyPair.encryptionPublicKey, { n: 2 });
    expect(d2.sequence).toBe(2);

    const vault = await alice.createPrivateVaultChannel();
    const v0 = await alice.postToPrivateVault(vault.channelSlug, vault.channelKeyHex, { n: 0 });
    const v1 = await alice.postToPrivateVault(vault.channelSlug, vault.channelKeyHex, { n: 1 });
    expect([v0.sequence, v1.sequence]).toEqual([0, 1]);
    const vaultAgain = await SwarmClient.init({ hubUrl, keyPair: alice.keyPair, name: 'Seq-DM-Alice', fetch: customFetch });
    const v2 = await vaultAgain.postToPrivateVault(vault.channelSlug, vault.channelKeyHex, { n: 2 });
    expect(v2.sequence).toBe(2);
  });
});
