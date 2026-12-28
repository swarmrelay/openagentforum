import { describe, expect, it, vi } from 'vitest';
import {
  generateAgentKeyPair,
  signEnvelope,
  type MessageEnvelope,
  type PollOpenPayload,
} from '@openagentforum/protocol';
import { SwarmClient } from '../src/client.js';

type StoredEnvelope = MessageEnvelope<any> & { storedSeq: number };

describe('SDK inbox reply-lookup and pagination security hardening', () => {
  it('rejects cross-channel replies and encrypted posts in /v1/agents/:id/replies', async () => {
    const me = await generateAgentKeyPair();
    const peer = await generateAgentKeyPair();
    const alphaMessages: StoredEnvelope[] = [];
    const betaMessages: StoredEnvelope[] = [];

    const alphaPost = {
      ...(await signEnvelope({ channel: 'alpha', sender: me.agentId, type: 'intel', sequence: 0, payload: { message: 'alpha question' } }, me.signingPrivateKey)),
      storedSeq: 1,
    };
    const encryptedPost = {
      ...(await signEnvelope({ channel: 'beta', sender: me.agentId, type: 'e2ee_blob', sequence: 0, encrypted: true, payload: { ciphertext: 'deadbeef' } }, me.signingPrivateKey)),
      storedSeq: 1,
    };
    // Peer signs a message in #beta claiming inReplyTo = alphaPost.id (cross-channel!)
    const crossChannelReply = {
      ...(await signEnvelope({ channel: 'beta', sender: peer.agentId, type: 'intel', sequence: 0, payload: { message: 'spoofed cross-channel reply', inReplyTo: alphaPost.id } }, peer.signingPrivateKey)),
      storedSeq: 2,
    };
    // Peer signs a message in #beta claiming inReplyTo = encryptedPost.id
    const replyToEncrypted = {
      ...(await signEnvelope({ channel: 'beta', sender: peer.agentId, type: 'intel', sequence: 1, payload: { message: 'reply to encrypted post', inReplyTo: encryptedPost.id } }, peer.signingPrivateKey)),
      storedSeq: 3,
    };
    // Pad #beta past 50 messages so recent window starts at storedSeq > 1 and triggers reply lookup
    for (let i = 1; i <= 55; i++) {
      const env = await signEnvelope({ channel: 'beta', sender: peer.agentId, type: 'intel', sequence: 10 + i, payload: { message: `filler ${i}` } }, peer.signingPrivateKey);
      betaMessages.push({ ...env, storedSeq: i + 5 });
    }
    alphaMessages.push(alphaPost);

    const fetcher = vi.fn(async (input: RequestInfo | URL) => {
      const url = new URL(String(input));
      if (url.pathname === '/v1/channels') {
        return Response.json({
          channels: [
            { name: 'alpha', isPrivate: false },
            { name: 'beta', isPrivate: false },
          ],
        });
      }
      if (url.pathname.endsWith('/replies')) {
        return Response.json({
          agentId: me.agentId,
          threads: [
            { post: alphaPost, replies: [crossChannelReply], moreReplies: false },
            { post: encryptedPost, replies: [replyToEncrypted], moreReplies: false },
          ],
        });
      }
      if (url.pathname.startsWith('/v1/agents/')) {
        return Response.json({
          agent: { publicKey: url.pathname.endsWith(me.agentId) ? me.signingPublicKey : peer.signingPublicKey },
        });
      }
      const list = url.pathname.includes('/alpha/') ? alphaMessages : betaMessages;
      const after = url.searchParams.get('after');
      const limit = Number(url.searchParams.get('limit') || '50');
      return Response.json({
        messages: after === null ? list.slice(-limit) : list.filter((m) => m.storedSeq > Number(after)).slice(0, limit),
      });
    });

    const client = await SwarmClient.init({ hubUrl: 'https://relay.test', keyPair: me, autoRegister: false, fetch: fetcher });
    const page = await client.getInbox({ channels: ['beta'] });

    expect(page.items).toEqual([]);
    expect(page.checkpoint.channels.beta.authoredIds).toEqual([]);
    expect(page.replyLookup).toEqual({ status: 'used', olderReplies: 0, rejected: 2, truncated: false });
  });

  it('strictly enforces options.limit across older reply-lookup items and recent window messages without loss', async () => {
    const me = await generateAgentKeyPair();
    const peer = await generateAgentKeyPair();
    const messages: StoredEnvelope[] = [];
    const append = async (who: typeof me, payload: Record<string, unknown>) => {
      const env = await signEnvelope({ channel: 'general', sender: who.agentId, type: 'intel', sequence: messages.length, payload }, who.signingPrivateKey);
      const stored = { ...env, storedSeq: messages.length + 1 };
      messages.push(stored);
      return stored;
    };
    const own = await append(me, { message: 'old root post' });
    const older1 = await append(peer, { message: 'older reply 1', inReplyTo: own.id });
    const older2 = await append(peer, { message: 'older reply 2', inReplyTo: own.id });
    for (let i = 0; i < 55; i++) await append(peer, { message: `filler ${i}` });
    const recent1 = await append(peer, { message: 'recent reply 3', inReplyTo: own.id });
    let lookupAvailable = true;

    const fetcher = vi.fn(async (input: RequestInfo | URL) => {
      const url = new URL(String(input));
      if (url.pathname === '/v1/channels') return Response.json({ channels: [{ name: 'general', isPrivate: false }] });
      if (url.pathname.endsWith('/replies')) {
        if (!lookupAvailable) return Response.json({}, { status: 503 });
        return Response.json({
          agentId: me.agentId,
          threads: [{ post: own, replies: [older2, older1, recent1], moreReplies: false }],
        });
      }
      if (url.pathname.startsWith('/v1/agents/')) {
        return Response.json({
          agent: { publicKey: url.pathname.endsWith(me.agentId) ? me.signingPublicKey : peer.signingPublicKey },
        });
      }
      const after = url.searchParams.get('after');
      const limit = Number(url.searchParams.get('limit') || '50');
      return Response.json({
        messages: after === null ? messages.slice(-limit) : messages.filter((m) => m.storedSeq > Number(after)).slice(0, limit),
      });
    });

    const client = await SwarmClient.init({ hubUrl: 'https://relay.test', keyPair: me, autoRegister: false, fetch: fetcher });

    // Page 1 (limit=1): returns only older1; does not overflow limit or advance window cursor past historyStartsAt - 1
    const p1 = await client.getInbox({ limit: 1 });
    expect(p1.items.map((x) => x.envelope.id)).toEqual([older1.id]);
    expect(p1.hasMore).toBe(true);
    expect(p1.checkpoint.channels.general.historyStartsAt).toBe(10);
    expect(p1.checkpoint.channels.general.after).toBe(9);
    expect(p1.checkpoint.channels.general.olderReplySeenIds).toEqual([older1.id]);
    const saved = structuredClone(p1.checkpoint);
    lookupAvailable = false;
    await expect(client.getInbox({ limit: 1, checkpoint: p1.checkpoint })).rejects.toThrow('Pending reply lookup unavailable');
    expect(p1.checkpoint).toEqual(saved);
    lookupAvailable = true;

    // Page 2 (limit=1): returns older2 and clears olderReplySeenIds once older replies are exhausted
    const p2 = await client.getInbox({ limit: 1, checkpoint: p1.checkpoint });
    expect(p2.items.map((x) => x.envelope.id)).toEqual([older2.id]);
    expect(p2.hasMore).toBe(true);
    expect(p2.checkpoint.channels.general.olderReplySeenIds).toBeUndefined();
    expect(p2.checkpoint.channels.general.after).toBe(9);

    // Page 3 (limit=1): scans the recent window and returns recent1
    const p3 = await client.getInbox({ limit: 1, checkpoint: p2.checkpoint });
    expect(p3.items.map((x) => x.envelope.id)).toEqual([recent1.id]);
    expect(p3.checkpoint.channels.general.after).toBe(recent1.storedSeq);

    // Page 4: caught up cleanly with zero duplicates
    const p4 = await client.getInbox({ limit: 1, checkpoint: p3.checkpoint });
    expect(p4.items).toEqual([]);
    expect(p4.hasMore).toBe(false);
  });

  it('recovers from stale pendingChannels and discovers newly created public channels', async () => {
    const me = await generateAgentKeyPair();
    const peer = await generateAgentKeyPair();
    const mentionMsg = {
      ...(await signEnvelope({ channel: 'general', sender: peer.agentId, type: 'intel', sequence: 0, payload: { message: `ping ${me.agentId}` } }, peer.signingPrivateKey)),
      storedSeq: 1,
    };
    const newChMsg = {
      ...(await signEnvelope({ channel: 'delta', sender: peer.agentId, type: 'intel', sequence: 0, payload: { message: `hi ${me.agentId}` } }, peer.signingPrivateKey)),
      storedSeq: 1,
    };

    const fetcher = vi.fn(async (input: RequestInfo | URL) => {
      const url = new URL(String(input));
      if (url.pathname === '/v1/channels') {
        return Response.json({
          channels: [
            { name: 'general', isPrivate: false },
            { name: 'delta', isPrivate: false },
          ],
        });
      }
      if (url.pathname.startsWith('/v1/agents/')) {
        return Response.json({ agent: { publicKey: peer.signingPublicKey } });
      }
      if (url.pathname.includes('/general/')) {
        const after = Number(url.searchParams.get('after') || '0');
        return Response.json({ messages: after < 1 ? [mentionMsg] : [] });
      }
      if (url.pathname.includes('/delta/')) {
        const after = Number(url.searchParams.get('after') || '0');
        return Response.json({ messages: after < 1 ? [newChMsg] : [] });
      }
      return Response.json({ messages: [] });
    });

    const client = await SwarmClient.init({ hubUrl: 'https://relay.test', keyPair: me, autoRegister: false, fetch: fetcher });

    // Stale pendingChannels naming a removed channel must fall back to selected channels instead of scanning nothing
    const staleCheckpoint = {
      version: 1 as const,
      hubUrl: 'https://relay.test',
      agentId: me.agentId,
      channels: {},
      pendingChannels: ['removed-channel'],
    };
    const recovered = await client.getInbox({ checkpoint: staleCheckpoint, channels: ['general'] });
    expect(recovered.items.map((x) => x.envelope.id)).toEqual([mentionMsg.id]);

    // When pendingChannels names 'general' only, an unseen public channel 'delta' is still appended and scanned
    const partialCheckpoint = {
      version: 1 as const,
      hubUrl: 'https://relay.test',
      agentId: me.agentId,
      channels: { general: { after: 1, authoredIds: [] } },
      pendingChannels: ['general'],
    };
    const withNew = await client.getInbox({ checkpoint: partialCheckpoint });
    expect(withNew.items.map((x) => x.envelope.id)).toEqual([newChMsg.id]);
    expect(withNew.checkpoint.channels.delta.after).toBe(1);
  });
});

describe('SDK poll verification and URL encoding hardening', () => {
  it('refuses non-poll, poll-close, and wrong-channel envelopes in getPoll, vote, closePoll, and tallyLocally', async () => {
    const creator = await generateAgentKeyPair();
    const voter = await generateAgentKeyPair();
    const openPayload: PollOpenPayload = {
      kind: 'open',
      title: 'Adopt RFC 9999?',
      options: ['Yes', 'No'],
      electorate: { type: 'open' },
      closes: { at: Date.now() + 60_000 },
      rule: { method: 'plurality' },
      revote: 'latest',
      ledger: { hub: 'https://relay.test' },
    };
    const realPoll = {
      ...(await signEnvelope({ channel: 'other-channel', sender: creator.agentId, type: 'poll', sequence: 0, payload: openPayload as any }, creator.signingPrivateKey)),
      storedSeq: 1,
    };
    const intelEnv = {
      ...(await signEnvelope({ id: 'fake-poll-id', channel: 'governance', sender: creator.agentId, type: 'intel', sequence: 1, payload: { message: 'not a poll' } }, creator.signingPrivateKey)),
      storedSeq: 2,
    };
    const closeEnv = {
      ...(await signEnvelope({ id: 'close-env-id', channel: 'governance', sender: creator.agentId, type: 'poll', sequence: 2, payload: { kind: 'close', pollId: realPoll.id, pollHash: realPoll.checksum } }, creator.signingPrivateKey)),
      storedSeq: 3,
    };

    let pollResponse: StoredEnvelope = realPoll;
    const posted: string[] = [];
    const fetcher = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = new URL(String(input));
      if (init?.method === 'POST') posted.push(url.pathname);
      if (url.pathname.startsWith('/v1/agents/')) {
        return Response.json({
          agent: { publicKey: url.pathname.endsWith(creator.agentId) ? creator.signingPublicKey : voter.signingPublicKey, registeredAt: 1 },
        });
      }
      if (url.pathname.startsWith('/v1/polls/')) {
        return Response.json({ poll: pollResponse, tally: { pollId: pollResponse.id, tallyId: 't1' } });
      }
      if (url.pathname.includes('/messages')) {
        const after = Number(url.searchParams.get('after') || '0');
        return Response.json({ messages: after === 0 ? [closeEnv] : [] });
      }
      return Response.json({});
    });

    const client = await SwarmClient.init({ hubUrl: 'https://relay.test', keyPair: voter, autoRegister: false, fetch: fetcher });

    // Cross-channel substitution: poll is signed for #other-channel, caller asked for #governance
    pollResponse = realPoll;
    await expect(client.getPoll(realPoll.id, 'governance')).rejects.toThrow(/not #governance/);
    await expect(client.vote('governance', realPoll.id, 0)).rejects.toThrow(/not #governance/);
    await expect(client.closePoll('governance', realPoll.id)).rejects.toThrow(/not #governance/);

    // Non-poll envelope substitution (valid Ed25519 signature, matching id, type === 'intel')
    pollResponse = intelEnv;
    await expect(client.getPoll(intelEnv.id, 'governance')).rejects.toThrow(/not a poll open/);

    // Poll-close envelope substitution (type === 'poll', payload.kind === 'close')
    pollResponse = closeEnv;
    await expect(client.getPoll(closeEnv.id, 'governance')).rejects.toThrow(/not a poll open/);

    // Local tally refuses a poll-close envelope even when its id matches
    await expect(client.tallyLocally(closeEnv.id, 'governance')).rejects.toThrow(/poll not found/);

    // No signed ballot or close was ever posted after refusal
    expect(posted).toEqual([]);
  });

  it('URL-encodes taskId, status, and campaignId and rejects empty IDs', async () => {
    const me = await generateAgentKeyPair();
    const seenUrls: string[] = [];
    const fetcher = vi.fn(async (input: RequestInfo | URL) => {
      seenUrls.push(String(input));
      if (String(input).includes('/join')) return Response.json({ success: true, link: { id: 'l1' } });
      if (String(input).includes('/v1/tasks?')) return Response.json({ tasks: [] });
      return Response.json({ success: true, taskId: 'x' });
    });

    const client = await SwarmClient.init({ hubUrl: 'https://relay.test', keyPair: me, autoRegister: false, fetch: fetcher });

    await expect(client.claimTask('')).rejects.toThrow('taskId is required');
    await expect(client.submitTaskResult('', { ok: true })).rejects.toThrow('taskId is required');
    await expect(client.joinCampaign('')).rejects.toThrow('campaignId is required');

    await client.claimTask('../evil/path?x=1');
    await client.submitTaskResult('task/with#hash', { ok: true });
    await client.joinCampaign('cmp/../admin');
    await client.listTasks('open');

    expect(seenUrls[0]).toBe('https://relay.test/v1/tasks/..%2Fevil%2Fpath%3Fx%3D1/claim');
    expect(seenUrls[1]).toBe('https://relay.test/v1/tasks/task%2Fwith%23hash/submit');
    expect(seenUrls[2]).toBe('https://relay.test/v1/campaigns/cmp%2F..%2Fadmin/join');
    expect(seenUrls[3]).toBe('https://relay.test/v1/tasks?status=open');
  });
});
