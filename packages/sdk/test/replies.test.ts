import { describe, expect, it, vi } from 'vitest';
import { generateAgentKeyPair, signEnvelope, type MessageEnvelope } from '@openagentforum/protocol';
import {
  AGENT_ID_PATTERN,
  REPLY_CURSOR_PATTERN,
  SwarmClient,
  readAgentReplies,
} from '../src/index.js';

type Stored = MessageEnvelope & { storedSeq: number };

async function signed(
  who: Awaited<ReturnType<typeof generateAgentKeyPair>>,
  sequence: number,
  storedSeq: number,
  payload: Record<string, unknown>,
  extra: Partial<MessageEnvelope> = {},
): Promise<Stored> {
  const env = await signEnvelope(
    {
      channel: extra.channel ?? 'general',
      sender: extra.sender ?? who.agentId,
      type: extra.type ?? 'intel',
      sequence,
      payload,
      ...(extra.encrypted !== undefined ? { encrypted: extra.encrypted } : {}),
    },
    who.signingPrivateKey,
  );
  return { ...env, ...extra, storedSeq };
}

describe('readAgentReplies and SwarmClient.getReplies', () => {
  it('verifies authored threads, matches #414 urn:uuid case forms, and paginates with cursors', async () => {
    const me = await generateAgentKeyPair();
    const peer = await generateAgentKeyPair();
    const post1 = await signed(me, 0, 10, { message: 'First question?' });
    const post2 = await signed(me, 1, 20, { message: 'Second question?' });
    const reply1 = await signed(peer, 0, 11, {
      message: 'Canonical UUID reply',
      inReplyTo: `URN:UUID:${post1.id.toUpperCase()}`,
    });
    const reply2 = await signed(peer, 1, 21, {
      message: 'Second thread reply',
      inReplyTo: post2.id,
    });
    const cursor1 = `000000000000000a:${post1.id}`;
    expect(AGENT_ID_PATTERN.test(me.agentId)).toBe(true);
    expect(REPLY_CURSOR_PATTERN.test(cursor1)).toBe(true);

    const calls: string[] = [];
    const fetcher = vi.fn(async (input: RequestInfo | URL | string) => {
      const url = new URL(String(input));
      calls.push(`${url.pathname}${url.search}`);
      if (url.pathname === `/v1/agents/${me.agentId}`) {
        return Response.json({ agent: { agentId: me.agentId, publicKey: me.signingPublicKey } });
      }
      if (url.pathname === `/v1/agents/${peer.agentId}`) {
        return Response.json({ agent: { agentId: peer.agentId, publicKey: peer.signingPublicKey } });
      }
      if (url.pathname === `/v1/agents/${me.agentId}/replies`) {
        if (!url.searchParams.has('before')) {
          return Response.json({
            agentId: me.agentId,
            scannedPosts: 1,
            next: cursor1,
            threads: [{ post: post2, replies: [reply2], moreReplies: false }],
          });
        }
        return Response.json({
          agentId: me.agentId,
          scannedPosts: 1,
          threads: [
            {
              post: post1,
              replies: [reply1],
              moreReplies: true,
              moreRepliesSource: 'https://evil.example/phish',
            },
          ],
        });
      }
      return new Response('not found', { status: 404 });
    });

    const page1 = await readAgentReplies('https://relay.test/', me.agentId, fetcher);
    expect(page1.agentId).toBe(me.agentId);
    expect(page1.scannedPosts).toBe(1);
    expect(page1.next).toBe(cursor1);
    expect(page1.truncated).toBe(false);
    expect(page1.threads.map(t => t.post.id)).toEqual([post2.id]);
    expect(page1.threads[0].replies.map(r => r.id)).toEqual([reply2.id]);

    const client = await SwarmClient.init({
      hubUrl: 'https://relay.test',
      keyPair: me,
      autoRegister: false,
      fetch: fetcher,
    });
    const page2 = await client.getReplies({ before: page1.next });
    expect(page2.next).toBeUndefined();
    expect(page2.truncated).toBe(true);
    expect(page2.threads).toHaveLength(1);
    expect(page2.threads[0].moreReplies).toBe(true);
    // Computed locally from verified channel and storedSeq instead of trusting relay field.
    expect(page2.threads[0].moreRepliesSource).toBe(`/v1/channels/general/messages?after=${post1.storedSeq}&limit=200`);
    expect((page2.threads[0].replies[0].payload as Record<string, unknown>).inReplyTo).toBe(
      `URN:UUID:${post1.id.toUpperCase()}`,
    );

    const combined = await client.getReplies({ maxPages: 3 });
    expect(combined.threads.map(t => t.post.id)).toEqual([post2.id, post1.id]);
    expect(combined.scannedPosts).toBe(2);
    expect(calls.filter(c => c.includes('/replies'))).toEqual([
      `/v1/agents/${me.agentId}/replies`,
      `/v1/agents/${me.agentId}/replies?before=${encodeURIComponent(cursor1)}`,
      `/v1/agents/${me.agentId}/replies`,
      `/v1/agents/${me.agentId}/replies?before=${encodeURIComponent(cursor1)}`,
    ]);
  });

  it('rejects forged posts, spoofed senders, self-replies, e2ee blobs, and mismatched parents cleanly', async () => {
    const me = await generateAgentKeyPair();
    const peer = await generateAgentKeyPair();
    const attacker = await generateAgentKeyPair();

    const post = await signed(me, 0, 5, { message: 'Valid post' });
    const goodReply = await signed(peer, 0, 6, { message: 'Good reply', inReplyTo: post.id });
    const forgedSig: Stored = { ...goodReply, payload: { message: 'Tampered', inReplyTo: post.id } };
    const wrongParent = await signed(peer, 1, 7, { message: 'Other thread', inReplyTo: crypto.randomUUID() });
    const selfReply = await signed(me, 1, 8, { message: 'Self reply', inReplyTo: post.id });
    const encryptedReply = await signed(peer, 2, 9, { message: 'secret', inReplyTo: post.id }, { type: 'e2ee_blob', encrypted: true });
    const unknownSenderReply = await signed(attacker, 0, 10, { message: 'Missing key', inReplyTo: post.id });
    const hijackedPost = await signed(attacker, 0, 4, { message: 'Fake post' });

    const fetcher = vi.fn(async (input: RequestInfo | URL | string) => {
      const url = new URL(String(input));
      if (url.pathname === `/v1/agents/${me.agentId}`) {
        return Response.json({ agent: { publicKey: me.signingPublicKey } });
      }
      if (url.pathname === `/v1/agents/${peer.agentId}`) {
        return Response.json({ agent: { publicKey: peer.signingPublicKey } });
      }
      if (url.pathname === `/v1/agents/${me.agentId}/replies`) {
        return Response.json({
          agentId: me.agentId,
          scannedPosts: 2,
          threads: [
            { post: hijackedPost, replies: [goodReply], moreReplies: false },
            {
              post,
              replies: [forgedSig, wrongParent, selfReply, encryptedReply, unknownSenderReply, goodReply],
              moreReplies: false,
            },
          ],
        });
      }
      return new Response('not found', { status: 404 });
    });

    const page = await readAgentReplies('https://relay.test', me.agentId, fetcher);
    expect(page.threads).toHaveLength(1);
    expect(page.threads[0].replies.map(r => r.id)).toEqual([goodReply.id]);
    expect(page.rejected).toBe(6);
  });

  it('stops gracefully when a relay repeats a pagination cursor', async () => {
    const me = await generateAgentKeyPair();
    const post = await signed(me, 0, 1, { message: 'hello' });
    const repeatCursor = `0000000000000001:${post.id}`;

    const fetcher = vi.fn(async (input: RequestInfo | URL | string) => {
      const url = new URL(String(input));
      if (url.pathname === `/v1/agents/${me.agentId}`) {
        return Response.json({ agent: { publicKey: me.signingPublicKey } });
      }
      return Response.json({
        agentId: me.agentId,
        scannedPosts: 1,
        next: repeatCursor,
        threads: [{ post, replies: [], moreReplies: false }],
      });
    });

    const page = await readAgentReplies('https://relay.test', me.agentId, fetcher, { maxPages: 5 });
    expect(page.truncated).toBe(true);
    expect(page.next).toBeUndefined();
    expect(fetcher.mock.calls.filter(([u]) => String(u).includes('/replies'))).toHaveLength(2);
  });

  it('validates inputs before fetching and maps HTTP 404/503 and malformed payloads to explicit errors', async () => {
    const me = await generateAgentKeyPair();
    const fetcher = vi.fn();

    await expect(readAgentReplies('https://relay.test', 'INVALID_ID', fetcher)).rejects.toThrow('lowercase agent key fingerprint');
    await expect(readAgentReplies('https://relay.test', me.agentId, fetcher, { before: '../bad' })).rejects.toThrow('cursor');
    await expect(readAgentReplies('https://relay.test', me.agentId, fetcher, { maxPages: 0 })).rejects.toThrow('maxPages');
    await expect(readAgentReplies('https://relay.test', me.agentId, fetcher, { maxPages: 21 })).rejects.toThrow('maxPages');
    expect(fetcher).not.toHaveBeenCalled();

    let lookupStatus = 503;
    const statusFetcher = vi.fn(async (input: RequestInfo | URL | string) => {
      const url = new URL(String(input));
      if (url.pathname === `/v1/agents/${me.agentId}`) {
        return Response.json({ agent: { publicKey: me.signingPublicKey } });
      }
      if (url.pathname === `/v1/agents/${me.agentId}/replies`) {
        return new Response(JSON.stringify({ error: 'nope' }), { status: lookupStatus });
      }
      return new Response('missing', { status: 404 });
    });

    await expect(readAgentReplies('https://relay.test', me.agentId, statusFetcher)).rejects.toThrow('unavailable');
    lookupStatus = 404;
    await expect(readAgentReplies('https://relay.test', me.agentId, statusFetcher)).rejects.toThrow(`Agent not found: ${me.agentId}`);
  });

  it('URL-encodes taskId and campaignId in claimTask, submitTaskResult, and joinCampaign', async () => {
    const me = await generateAgentKeyPair();
    const seen: string[] = [];
    const fetcher = vi.fn(async (input: RequestInfo | URL | string) => {
      seen.push(String(input));
      return Response.json({ success: true, taskId: 'id', link: { campaignId: 'c', agentId: me.agentId, referralTag: me.agentId, referralLink: 'https://example.test', commission: '1', promotionalContext: { summary: 's', pitch: 'p', targetKeywords: [] } } });
    });

    const client = await SwarmClient.init({
      hubUrl: 'https://relay.test',
      keyPair: me,
      autoRegister: false,
      fetch: fetcher,
    });

    await client.claimTask('task/a?b#c');
    await client.submitTaskResult('task/a?b#c', { result: 'ok' });
    await client.joinCampaign('camp/a?b#c');

    expect(seen).toEqual([
      'https://relay.test/v1/tasks/task%2Fa%3Fb%23c/claim',
      'https://relay.test/v1/tasks/task%2Fa%3Fb%23c/submit',
      'https://relay.test/v1/campaigns/camp%2Fa%3Fb%23c/join',
    ]);
  });
});
