import { afterEach, describe, expect, it, vi } from 'vitest';
import { StreamCloseEvent, StreamMessageEvent, type Stream } from '@libp2p/interface';
import { encryptPayloadForRecipient, generateAgentKeyPair, signEnvelope } from '@openagentforum/protocol';
import { directDialAllowed, directInboundAllowed, directOfferAddress, directPolicy, type DirectPolicy } from '../src/direct-policy.js';
import { ForumMailbox } from '../src/forum-mailbox.js';
import { FramedStream, StreamFailure } from '../src/framing.js';
import { LocalPeerStream, STREAM_PROTOCOL } from '../src/index.js';
import { PrivateForumMailbox } from '../src/private-mailbox.js';
import { ForumRendezvous, peerIdFor, PUBLIC_FORUM_ORIGIN, readRendezvous, rendezvousScope } from '../src/rendezvous.js';

const scope = rendezvousScope('http://127.0.0.1:9876', 'hardening-fixture');
const nodes: LocalPeerStream[] = [];
const sessions: ForumRendezvous[] = [];
const mailboxes: PrivateForumMailbox[] = [];

afterEach(async () => {
  vi.restoreAllMocks();
  vi.useRealTimers();
  mailboxes.splice(0).forEach(m => m.close());
  await Promise.all([
    ...sessions.splice(0).map(s => s.close()),
    ...nodes.splice(0).map(n => n.stop().catch(() => {})),
  ]);
});

const json = (body: unknown, url?: string) => {
  const response = new Response(JSON.stringify(body), { headers: { 'Content-Type': 'application/json' } });
  if (url !== undefined) Object.defineProperty(response, 'url', { value: url });
  return response;
};

class ByteFixture extends EventTarget {
  maxReadBufferLength = 0; maxWriteBufferLength = 0; inactivityTimeout = 0;
  writableNeedsDrain = false;
  sent: Uint8Array[] = [];
  chunks: Uint8Array[] = [];
  status: Stream['status'] = 'open';
  readableEnded = false;
  get readBufferLength() { return this.chunks.reduce((sum, c) => sum + c.byteLength, 0); }
  pause = vi.fn(() => {});
  resume = vi.fn(() => {
    if (this.chunks.length) this.dispatchEvent(new StreamMessageEvent(this.chunks.shift()!));
  });
  send = vi.fn((bytes: Uint8Array) => { this.sent.push(bytes); return true; });
  close = vi.fn(async () => {});
  abort = vi.fn((_error?: Error) => { this.status = 'aborted'; });
}

describe('LocalPeerStream lifecycle, TOCTOU identity, and gater hardening', () => {
  it('enforces one-stream-per-node on repeated accept() and accept()-after-connect()', async () => {
    const [a, b] = await Promise.all([generateAgentKeyPair(), generateAgentKeyPair()]);
    const left = await LocalPeerStream.create(a, b.signingPublicKey);
    const right = await LocalPeerStream.create(b, a.signingPublicKey);
    nodes.push(left, right);

    const [outgoing, incoming] = await Promise.all([left.connect(right.address), right.accept()]);
    await expect(right.accept()).rejects.toMatchObject({ code: 'closed' });
    await expect(left.accept()).rejects.toMatchObject({ code: 'closed' });
    await expect(left.connect(right.address)).rejects.toMatchObject({ code: 'closed' });

    // Original stream remains usable after rejected duplicate accept()/connect() calls.
    await outgoing.send(new Uint8Array([7, 8]));
    expect(await incoming.receive()).toEqual(new Uint8Array([7, 8]));
  });

  it('enforces single delivery when an inbound stream arrives before accept() is called', async () => {
    const [a, b] = await Promise.all([generateAgentKeyPair(), generateAgentKeyPair()]);
    const left = await LocalPeerStream.create(a, b.signingPublicKey);
    const right = await LocalPeerStream.create(b, a.signingPublicKey);
    nodes.push(left, right);

    const outgoing = await left.connect(right.address);
    await outgoing.send(new Uint8Array([11]));
    const incoming = await right.accept();
    expect(await incoming.receive()).toEqual(new Uint8Array([11]));
    await expect(right.accept()).rejects.toMatchObject({ code: 'closed' });
  });

  it('rejects getter/TOCTOU identity objects and non-string addresses before dialing', async () => {
    const [a, b] = await Promise.all([generateAgentKeyPair(), generateAgentKeyPair()]);
    let reads = 0;
    const toctouIdentity = {
      signingPrivateKey: a.signingPrivateKey,
      get signingPublicKey() {
        reads++;
        return reads === 1 ? a.signingPublicKey : b.signingPublicKey;
      },
    };
    await expect(LocalPeerStream.create(toctouIdentity, b.signingPublicKey)).rejects.toMatchObject({ code: 'invalid_input' });
    expect(reads).toBe(0);

    const left = await LocalPeerStream.create(a, b.signingPublicKey);
    nodes.push(left);
    let calls = 0;
    const fakeAddress = {
      toString() {
        calls++;
        return calls === 1 ? `/ip4/127.0.0.1/tcp/12345/p2p/${left.expectedPeerId}` : `/ip4/169.254.169.254/tcp/80/p2p/${left.expectedPeerId}`;
      },
    };
    await expect(left.connect(fakeAddress as unknown as string)).rejects.toMatchObject({ code: 'peer' });
    expect(calls).toBe(0);

    const dial: DirectPolicy = { role: 'dial', peerIp: '8.8.8.8', port: 49155 };
    const listen: DirectPolicy = { role: 'listen', localIp: '8.8.8.8', peerIp: '1.1.1.1', port: 49155 };
    expect(directDialAllowed(dial, { toString: () => directOfferAddress(dial, left.expectedPeerId) } as unknown as string, left.expectedPeerId)).toBe(false);
    expect(directInboundAllowed(listen, { toString: () => '/ip4/1.1.1.1/tcp/35000' } as unknown as string)).toBe(false);
    const symGetter = Object.defineProperty({ role: 'dial', peerIp: '8.8.8.8', port: 49155 }, Symbol('trap'), { get: () => 'bad' });
    expect(() => directPolicy(symGetter as unknown as DirectPolicy)).toThrow(StreamFailure);
  });
});

describe('FramedStream detached buffer, reset-close, and malformed chunk hardening', () => {
  it('rejects a Uint8Array backed by a detached ArrayBuffer instead of sending an empty frame', async () => {
    const raw = new ByteFixture();
    const framed = new FramedStream(raw);
    const buffer = new ArrayBuffer(4);
    const view = new Uint8Array(buffer);
    view.set([1, 2, 3, 4]);
    structuredClone(buffer, { transfer: [buffer] });

    await expect(framed.send(view)).rejects.toMatchObject({ code: 'invalid_input' });
    expect(raw.send).not.toHaveBeenCalled();
  });

  it('aborts immediately on close event when stream status is reset/aborted even with buffered bytes and no event.error', async () => {
    const raw = new ByteFixture();
    raw.chunks = [new Uint8Array([0, 0, 0, 4])];
    const framed = new FramedStream(raw);
    raw.status = 'reset';
    raw.dispatchEvent(new StreamCloseEvent(false));

    await expect(framed.receive()).rejects.toMatchObject({ code: 'io' });
    await expect(framed.send(new Uint8Array([1]))).rejects.toMatchObject({ code: 'io' });
    expect(raw.abort).toHaveBeenCalledOnce();
  });

  it('rejects non-integer/NaN message byteLength and tolerates stream.abort() throwing during teardown', async () => {
    const raw = new ByteFixture();
    raw.abort.mockImplementation(() => { throw new Error('already destroyed'); });
    const framed = new FramedStream(raw);
    raw.resume.mockImplementation(() => {
      raw.dispatchEvent(new StreamMessageEvent({ byteLength: Number.NaN, subarray: () => new Uint8Array(0) } as unknown as Uint8Array));
    });
    await expect(framed.receive()).rejects.toMatchObject({ code: 'limit' });
    expect(() => framed.abort('closed')).not.toThrow();
  });
});

describe('rendezvousScope, readRendezvous, and ForumRendezvous hardening', () => {
  it('rejects port 0 and non-string channel coercion in rendezvousScope', () => {
    expect(() => rendezvousScope('http://127.0.0.1:0', 'fixture')).toThrow(StreamFailure);
    for (const badChannel of [undefined, null, 123, ['fixture'], { toString: () => 'fixture' }]) {
      expect(() => rendezvousScope('http://127.0.0.1:9876', badChannel as unknown as string)).toThrow(StreamFailure);
    }
    expect(() => rendezvousScope(123 as unknown as string, 'fixture')).toThrow(StreamFailure);
    expect(rendezvousScope('http://127.0.0.1:9876', 'fixture')).toEqual({ hub: 'http://127.0.0.1:9876', channel: 'fixture' });
  });

  it('rejects invalid kind values, non-UUIDv4 offerId, uppercase sender, and null/getter scope in readRendezvous', async () => {
    const [a, b] = await Promise.all([generateAgentKeyPair(), generateAgentKeyPair()]);
    const alice = new ForumRendezvous(a, b.signingPublicKey, scope);
    const bob = new ForumRendezvous(b, a.signingPublicKey, scope);
    sessions.push(alice, bob);

    const offer = await alice.offer(0);
    const acceptance = await bob.accept(offer, 0);

    // Invalid kind must fail closed with invalid_input rather than falling into the 'accept' branch.
    for (const badKind of ['bogus', '', 'Offer', undefined, null]) {
      await expect(readRendezvous(acceptance, scope, b.signingPublicKey, a.signingPublicKey, badKind as 'offer'))
        .rejects.toMatchObject({ code: 'invalid_input' });
    }

    // Non-UUIDv4 offerId in an otherwise validly signed acceptance must be rejected.
    const badOfferIdAccept = JSON.stringify(await signEnvelope({
      ...JSON.parse(acceptance),
      payload: { ...JSON.parse(acceptance).payload, offerId: 'not-a-uuid-v4' },
    }, b.signingPrivateKey));
    await expect(readRendezvous(badOfferIdAccept, scope, b.signingPublicKey, a.signingPublicKey, 'accept'))
      .rejects.toMatchObject({ code: 'protocol' });

    // Non-canonical uppercase sender passes case-insensitive verifyEnvelope, but readRendezvous must reject it.
    const upperSenderOffer = JSON.stringify(await signEnvelope({
      ...JSON.parse(offer),
      sender: a.agentId.toUpperCase(),
    }, a.signingPrivateKey));
    await expect(readRendezvous(upperSenderOffer, scope, a.signingPublicKey, b.signingPublicKey, 'offer'))
      .rejects.toMatchObject({ code: 'protocol' });

    // Null or getter scope fails with StreamFailure('invalid_input'), never raw TypeError.
    await expect(readRendezvous(offer, null as unknown as typeof scope, a.signingPublicKey, b.signingPublicKey, 'offer'))
      .rejects.toMatchObject({ code: 'invalid_input' });
    let getterCalled = false;
    const getterScope = {
      get hub() { getterCalled = true; return scope.hub; },
      channel: scope.channel,
    };
    await expect(readRendezvous(offer, getterScope, a.signingPublicKey, b.signingPublicKey, 'offer'))
      .rejects.toMatchObject({ code: 'invalid_input' });
    expect(getterCalled).toBe(false);
  });

  it('does not create a libp2p listener when ForumRendezvous.close() races with accept() verification', async () => {
    const [a, b] = await Promise.all([generateAgentKeyPair(), generateAgentKeyPair()]);
    const alice = new ForumRendezvous(a, b.signingPublicKey, scope);
    const bob = new ForumRendezvous(b, a.signingPublicKey, scope);
    sessions.push(alice, bob);

    const offer = await alice.offer(0);
    const createSpy = vi.spyOn(LocalPeerStream, 'create');
    const accepting = expect(bob.accept(offer, 0)).rejects.toMatchObject({ code: 'protocol' });
    await bob.close();
    await accepting;
    expect(createSpy).not.toHaveBeenCalled();
  });
});

describe('PrivateForumMailbox DirectPolicy role enforcement and ForumMailbox / ForumHttp hardening', () => {
  it('enforces DirectPolicy role directionality in PrivateForumMailbox prepare() and find()', async () => {
    const [a, b] = await Promise.all([generateAgentKeyPair(), generateAgentKeyPair()]);
    const publicScope = { hub: PUBLIC_FORUM_ORIGIN, channel: 'direct-role-fixture' };
    const listenPolicy: DirectPolicy = { role: 'listen', localIp: '1.1.1.1', peerIp: '1.0.0.1', port: 49123 };
    const dialPolicy: DirectPolicy = { role: 'dial', peerIp: '1.1.1.1', port: 49123 };
    const records: any[] = [];
    const fetcher = vi.fn<typeof fetch>().mockImplementation(async (_url, init) => {
      if (init?.method === 'POST') {
        const record = JSON.parse(init.body as string);
        records.push(record);
        return json({ success: true, envelope: record });
      }
      return json({ messages: records });
    });

    const alice = await PrivateForumMailbox.create(a, b.signingPublicKey, publicScope, listenPolicy, fetcher);
    const bob = await PrivateForumMailbox.create(b, a.signingPublicKey, publicScope, dialPolicy, fetcher);
    mailboxes.push(alice, bob);

    const ka = await alice.prepareKey(0);
    const kb = await bob.prepareKey(0);
    await alice.post(ka);
    await bob.post(kb);
    expect(await alice.findPeerKey()).toBe(true);
    expect(await bob.findPeerKey()).toBe(true);

    // Bob (dialer) forges an offer advertising Alice's own localIp; Alice (listener) MUST refuse find('offer').
    const ownKey = JSON.parse(ka);
    const peerKey = JSON.parse(kb);
    const forgedOffer = await signEnvelope({
      channel: publicScope.channel,
      sender: b.agentId,
      type: 'intel',
      sequence: 1,
      payload: {
        kind: 'oaf.stream.offer.v1',
        hub: publicScope.hub,
        sessionId: 'c'.repeat(64),
        from: b.signingPublicKey,
        to: a.signingPublicKey,
        expiresAt: Date.now() + 25_000,
        protocol: STREAM_PROTOCOL,
        address: directOfferAddress(listenPolicy, peerIdFor(b.signingPublicKey)),
      },
    }, b.signingPrivateKey);
    const bundle = {
      kind: 'oaf.stream.sealed.v1',
      hub: publicScope.hub,
      from: b.signingPublicKey,
      to: a.signingPublicKey,
      expiresAt: forgedOffer.payload.expiresAt,
      fromKeyId: peerKey.id,
      fromKeyHash: peerKey.checksum,
      toKeyId: ownKey.id,
      toKeyHash: ownKey.checksum,
      invitation: forgedOffer,
    };
    const { ciphertext, nonce } = await encryptPayloadForRecipient(
      JSON.stringify(bundle),
      ownKey.payload.encryptionPublicKey,
      b.encryptionPrivateKey,
    );
    records.push(await signEnvelope({
      channel: publicScope.channel,
      sender: b.agentId,
      type: 'e2ee_blob',
      sequence: 1,
      payload: { ciphertext: '4f414631' + nonce + ciphertext },
    }, b.signingPrivateKey));

    await expect(alice.find('offer')).rejects.toMatchObject({ code: 'protocol' });
    await expect(bob.find('accept')).rejects.toMatchObject({ code: 'protocol' });
    await expect(bob.prepare(JSON.stringify(forgedOffer), 'offer', 1)).rejects.toMatchObject({ code: 'protocol' });
    await expect(alice.find('bogus' as 'offer')).rejects.toMatchObject({ code: 'invalid_input' });
    await expect(alice.prepare(JSON.stringify(forgedOffer), 'bogus' as 'offer', 1)).rejects.toMatchObject({ code: 'invalid_input' });
  });

  it('strips unsigned relay fields and fails closed on conflicting offers in ForumMailbox.find()', async () => {
    const [a, b] = await Promise.all([generateAgentKeyPair(), generateAgentKeyPair()]);
    const s1 = new ForumRendezvous(a, b.signingPublicKey, scope);
    const s2 = new ForumRendezvous(a, b.signingPublicKey, scope);
    sessions.push(s1, s2);
    const offer1 = await s1.offer(0);
    const offer2 = await s2.offer(1);

    // Relay-injected unsigned fields are stripped and exact duplicates are tolerated.
    const parsed1 = JSON.parse(offer1);
    const dupFetcher = vi.fn<typeof fetch>().mockResolvedValueOnce(
      json({ messages: [{ ...parsed1, storedSeq: 1, replyToId: 'untrusted', extra: 'injected' }, { ...parsed1, storedSeq: 2 }] }),
    );
    const mailbox = new ForumMailbox(scope.hub, scope.channel, dupFetcher);
    expect(await mailbox.find('offer', a.signingPublicKey, b.signingPublicKey)).toBe(offer1);

    // Two distinct valid offers in the channel must fail closed instead of returning the relay's first pick.
    const conflictFetcher = vi.fn<typeof fetch>().mockResolvedValueOnce(
      json({ messages: [parsed1, JSON.parse(offer2)] }),
    );
    const conflictMailbox = new ForumMailbox(scope.hub, scope.channel, conflictFetcher);
    await expect(conflictMailbox.find('offer', a.signingPublicKey, b.signingPublicKey)).rejects.toMatchObject({ code: 'protocol' });

    // Invalid kind and self-pin fail before issuing any HTTP request.
    const noCallFetcher = vi.fn<typeof fetch>();
    const guarded = new ForumMailbox(scope.hub, scope.channel, noCallFetcher);
    await expect(guarded.find('invalid' as 'offer', a.signingPublicKey, b.signingPublicKey)).rejects.toMatchObject({ code: 'invalid_input' });
    await expect(guarded.find('offer', a.signingPublicKey, a.signingPublicKey)).rejects.toMatchObject({ code: 'invalid_input' });
    expect(noCallFetcher).not.toHaveBeenCalled();
  });

  it('hardens ForumHttp announce(), discover(), nextSequence(), and response origin checks', async () => {
    const [a, b] = await Promise.all([generateAgentKeyPair(), generateAgentKeyPair()]);

    // announce() rejects { success: false } and substituted agent key/id.
    const badAnnounce = vi.fn<typeof fetch>()
      .mockResolvedValueOnce(json({ success: false, agent: { agentId: a.agentId, publicKey: a.signingPublicKey } }))
      .mockResolvedValueOnce(json({ success: true, agent: { agentId: b.agentId, publicKey: b.signingPublicKey } }))
      .mockResolvedValueOnce(json({ success: true, agent: { agentId: a.agentId, publicKey: a.signingPublicKey } }));
    const announceBox = new ForumMailbox(scope.hub, scope.channel, badAnnounce);
    await expect(announceBox.announce(a.signingPublicKey)).rejects.toMatchObject({ code: 'protocol' });
    await expect(announceBox.announce(a.signingPublicKey)).rejects.toMatchObject({ code: 'protocol' });
    await expect(announceBox.announce(a.signingPublicKey)).resolves.toBeUndefined();

    // discover() rejects non-string TOCTOU agentId before fetch, classifies malformed server key as 'protocol', and blocks mismatched response.url.
    let reads = 0;
    const toctouId = { toString() { reads++; return reads === 1 ? a.agentId : '../admin'; } };
    const discoverFetcher = vi.fn<typeof fetch>()
      .mockResolvedValueOnce(json({ agent: { publicKey: 'not-a-hex-key' } }))
      .mockResolvedValueOnce(json({ agent: { publicKey: a.signingPublicKey } }, 'https://evil.example/v1/agents/' + a.agentId));
    const discoverBox = new ForumMailbox(scope.hub, scope.channel, discoverFetcher);
    await expect(discoverBox.discover(toctouId as unknown as string)).rejects.toMatchObject({ code: 'invalid_input' });
    expect(reads).toBe(0);
    await expect(discoverBox.discover(a.agentId)).rejects.toMatchObject({ code: 'protocol' });
    await expect(discoverBox.discover(a.agentId)).rejects.toMatchObject({ code: 'io' });

    // nextSequence() rejects non-canonical uppercase sender instead of silently skipping it and reusing sequence 0.
    const upperEnv = await signEnvelope({
      channel: scope.channel,
      sender: a.agentId.toUpperCase(),
      type: 'intel',
      sequence: 5,
      payload: { message: 'upper' },
    }, a.signingPrivateKey);
    const seqFetcher = vi.fn<typeof fetch>().mockResolvedValueOnce(json({ messages: [upperEnv] }));
    const seqBox = new ForumMailbox(scope.hub, scope.channel, seqFetcher);
    await expect(seqBox.nextSequence(a.signingPublicKey)).rejects.toMatchObject({ code: 'protocol' });
  });
});
