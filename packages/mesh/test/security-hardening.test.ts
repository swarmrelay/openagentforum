import { spawn } from 'node:child_process';
import { once } from 'node:events';
import { mkdtempSync, readFileSync, rmSync, statSync } from 'node:fs';
import { createServer } from 'node:http';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { setTimeout as delay } from 'node:timers/promises';
import { fileURLToPath } from 'node:url';
import { afterAll, afterEach, describe, expect, it } from 'vitest';
import { finalizeEvent } from 'nostr-tools/pure';
import { WebSocketServer } from 'ws';
import { generateAgentKeyPair, signEnvelope } from '@openagentforum/protocol';
import { MeshNode, MAX_WIRE_BYTES, type EnvelopeEvent } from '../src/index.js';
import {
  KIND_ATTEST,
  KIND_ENVELOPE,
  MAX_CARRIED_CONTENT_BYTES,
  attestationPayload,
  bytesToHex,
  createAttestationEvent,
  generateSecretKey,
  getPublicKey,
  hexToBytes,
  nip19,
  parseNostrSecretKey,
  verifyCarriedEnvelope,
  verifyHubEnvelope,
  verifyLink,
} from '../src/nostr.js';
import { fetchVerifiedHubPubkey, type PubkeyCache } from '../src/hub-pubkey.js';

const nodes: MeshNode[] = [];
const tempDirs: string[] = [];

afterEach(() => {
  for (const dir of tempDirs.splice(0)) rmSync(dir, { recursive: true, force: true });
});

afterAll(async () => {
  await Promise.all(nodes.map((n) => n.stop().catch(() => {})));
});

function mkTempDir(prefix: string): string {
  const dir = mkdtempSync(join(tmpdir(), prefix));
  tempDirs.push(dir);
  return dir;
}

async function waitFor(check: () => boolean, label: string, ms = 10_000): Promise<void> {
  const deadline = Date.now() + ms;
  while (!check()) {
    if (Date.now() >= deadline) throw new Error(`timed out: ${label}`);
    await delay(25);
  }
}

describe('Nostr carried-envelope and mutual-attestation hardening', () => {
  it('rejects multi-tag smuggling, valueless tag bypasses, and oversized carried events', async () => {
    const agent = await generateAgentKeyPair();
    const sk = generateSecretKey();
    const envelope = await signEnvelope(
      { channel: 'general', sender: agent.agentId, type: 'intel', sequence: 0, payload: { message: 'legit' } },
      agent.signingPrivateKey
    );
    const content = JSON.stringify({ envelope, senderPublicKey: agent.signingPublicKey });
    const mk = (tags: string[][], rawContent = content) =>
      finalizeEvent({ kind: KIND_ENVELOPE, created_at: 1, tags, content: rawContent }, sk);

    // Extra conflicting t tag would be indexed by relays under #t: sec-research
    expect((await verifyCarriedEnvelope(mk([['t', 'general'], ['t', 'sec-research'], ['i', envelope.id]]))).error).toMatch(/t tag/);
    // Duplicate identical t tag is also rejected
    expect((await verifyCarriedEnvelope(mk([['t', 'general'], ['t', 'general'], ['i', envelope.id]]))).error).toMatch(/t tag/);
    // Extra conflicting i tag would be indexed under #i: spoofed
    expect((await verifyCarriedEnvelope(mk([['t', 'general'], ['i', envelope.id], ['i', 'urn:uuid:spoofed']]))).error).toMatch(/i tag/);
    // Malformed valueless oaf-channel tag followed by spoofed oaf-channel tag
    expect((await verifyCarriedEnvelope(mk([['t', 'general'], ['i', envelope.id], ['oaf-channel'], ['oaf-channel', 'sec-research']]))).error).toMatch(/oaf-channel/);
    // Conflicting duplicate oaf-sender tag
    expect((await verifyCarriedEnvelope(mk([['t', 'general'], ['i', envelope.id], ['oaf-sender', agent.agentId], ['oaf-sender', 'agent_0000000000000000']]))).error).toMatch(/oaf-sender/);
    // Conflicting duplicate oaf-id tag
    expect((await verifyCarriedEnvelope(mk([['t', 'general'], ['i', envelope.id], ['oaf-id', envelope.id], ['oaf-id', 'other-id']]))).error).toMatch(/oaf-id/);

    // Non-object envelope payload rejected cleanly
    expect((await verifyCarriedEnvelope(mk([['t', 'general'], ['i', envelope.id]], JSON.stringify({ envelope: [], senderPublicKey: agent.signingPublicKey })))).error).toMatch(/wire message/);

    // Oversized content fails closed before parsing
    const huge = finalizeEvent(
      { kind: KIND_ENVELOPE, created_at: 1, tags: [['t', 'general'], ['i', envelope.id]], content: 'x'.repeat(MAX_CARRIED_CONTENT_BYTES + 1) },
      sk
    );
    expect((await verifyCarriedEnvelope(huge)).error).toMatch(/byte limit/);
  });

  it('enforces attest discriminator, eventId/envelopeId cross-references, strict JSON types, and consistent tags in verifyLink', async () => {
    const agent = await generateAgentKeyPair();
    const sk = generateSecretKey();
    const npub = nip19.npubEncode(getPublicKey(sk));
    const nostrEventA = createAttestationEvent(sk, agent.agentId, agent.signingPublicKey);
    const nostrEventB = finalizeEvent(
      { kind: KIND_ATTEST, created_at: nostrEventA.created_at + 1, tags: [['i', agent.agentId], ['oaf', agent.agentId]], content: nostrEventA.content },
      sk
    );

    // Non-nostr attest discriminator must fail
    const wrongDisc = await signEnvelope(
      { channel: 'general', sender: agent.agentId, type: 'attest', sequence: 0, payload: { attest: 'revoke', npub } },
      agent.signingPrivateKey
    );
    const rDisc = await verifyLink({ agentId: agent.agentId, agentPublicKey: agent.signingPublicKey, npub, forumEnvelope: wrongDisc, nostrEvent: nostrEventA });
    expect(rDisc.linked).toBe(false);
    expect(rDisc.reasons.join(' ')).toMatch(/not a nostr attestation/);

    // Forum envelope pinning eventId A must reject a different Nostr event B
    const pinnedForum = await signEnvelope(
      { channel: 'general', sender: agent.agentId, type: 'attest', sequence: 1, payload: attestationPayload(npub, nostrEventA.id) },
      agent.signingPrivateKey
    );
    const rEventId = await verifyLink({ agentId: agent.agentId, agentPublicKey: agent.signingPublicKey, npub, forumEnvelope: pinnedForum, nostrEvent: nostrEventB });
    expect(rEventId.linked).toBe(false);
    expect(rEventId.reasons.join(' ')).toMatch(/eventId does not match/);

    // Nostr event pinning envelopeId must match the forum envelope id
    const nostrPinned = createAttestationEvent(sk, agent.agentId, agent.signingPublicKey, pinnedForum.id);
    const forumUnpinned = await signEnvelope(
      { channel: 'general', sender: agent.agentId, type: 'attest', sequence: 2, payload: attestationPayload(npub) },
      agent.signingPrivateKey
    );
    expect((await verifyLink({ agentId: agent.agentId, agentPublicKey: agent.signingPublicKey, npub, forumEnvelope: forumUnpinned, nostrEvent: nostrPinned })).linked).toBe(false);
    expect((await verifyLink({ agentId: agent.agentId, agentPublicKey: agent.signingPublicKey, npub, forumEnvelope: pinnedForum, nostrEvent: nostrPinned })).linked).toBe(false); // pinnedForum pinned eventA.id

    const forumMatchingBoth = await signEnvelope(
      { channel: 'general', sender: agent.agentId, type: 'attest', sequence: 3, payload: attestationPayload(npub) },
      agent.signingPrivateKey
    );
    const nostrMatchingBoth = createAttestationEvent(sk, agent.agentId, agent.signingPublicKey, forumMatchingBoth.id);
    expect((await verifyLink({ agentId: agent.agentId, agentPublicKey: agent.signingPublicKey, npub, forumEnvelope: forumMatchingBoth, nostrEvent: nostrMatchingBoth })).linked).toBe(true);

    // Conflicting agent tag on Nostr event must fail even if one tag matches
    const conflictingTagEvent = finalizeEvent(
      {
        kind: KIND_ATTEST,
        created_at: 1,
        tags: [['i', 'agent_0000000000000000'], ['oaf', agent.agentId]],
        content: JSON.stringify({ agentId: agent.agentId, publicKey: agent.signingPublicKey }),
      },
      sk
    );
    const rTag = await verifyLink({ agentId: agent.agentId, agentPublicKey: agent.signingPublicKey, npub, forumEnvelope: forumUnpinned, nostrEvent: conflictingTagEvent });
    expect(rTag.linked).toBe(false);
    expect(rTag.reasons.join(' ')).toMatch(/conflicting agent tag/);

    // Non-object JSON content & malformed agentPublicKey return structured failure instead of throwing
    const nullContentEvent = finalizeEvent(
      { kind: KIND_ATTEST, created_at: 1, tags: [['i', agent.agentId]], content: 'null' },
      sk
    );
    const rNull = await verifyLink({ agentId: agent.agentId, agentPublicKey: 'not-hex!', npub, forumEnvelope: forumUnpinned, nostrEvent: nullContentEvent });
    expect(rNull.linked).toBe(false);
    expect(rNull.reasons.join(' ')).toMatch(/64-character hex/);
    expect(rNull.reasons.join(' ')).toMatch(/JSON object/);
  });
});

describe('Strict hex decoding and cryptographic keypair validation', () => {
  it('rejects non-hex and odd-length strings in hexToBytes and validates secp256k1 keys in parseNostrSecretKey', () => {
    expect(hexToBytes('')).toEqual(new Uint8Array(0));
    expect(hexToBytes('0aFF10')).toEqual(new Uint8Array([0x0a, 0xff, 0x10]));
    expect(() => hexToBytes('abc')).toThrow(TypeError);
    expect(() => hexToBytes('zzzz')).toThrow(TypeError);
    expect(() => hexToBytes('0x1234')).toThrow(TypeError);
    expect(() => hexToBytes(null as any)).toThrow(TypeError);

    const sk = generateSecretKey();
    const skHex = bytesToHex(sk);
    expect(parseNostrSecretKey(`  ${skHex.toUpperCase()}\n`)).toEqual(sk);
    expect(() => parseNostrSecretKey('zz'.repeat(32))).toThrow(TypeError);
    expect(() => parseNostrSecretKey('aa'.repeat(31))).toThrow(TypeError);
    expect(() => parseNostrSecretKey('00'.repeat(32))).toThrow();
  });

  it('rejects truncated, wrong-curve, and mismatched Ed25519 identities in MeshNode.create', async () => {
    const a = await generateAgentKeyPair();
    const b = await generateAgentKeyPair();

    // Truncated/short private key would previously zero-pad the seed
    await expect(MeshNode.create({
      identity: { privateKeyHex: 'ab'.repeat(16), publicKeyHex: a.signingPublicKey },
      listen: [],
    })).rejects.toThrow(/Invalid mesh identity/);

    // Non-hex public key
    await expect(MeshNode.create({
      identity: { privateKeyHex: a.signingPrivateKey, publicKeyHex: 'zz'.repeat(32) },
      listen: [],
    })).rejects.toThrow(/Invalid mesh identity/);

    // X25519 key passed instead of Ed25519
    await expect(MeshNode.create({
      identity: { privateKeyHex: a.encryptionPrivateKey, publicKeyHex: a.encryptionPublicKey },
      listen: [],
    })).rejects.toThrow(/Invalid mesh identity/);

    // Mismatched Ed25519 private/public keypair
    await expect(MeshNode.create({
      identity: { privateKeyHex: a.signingPrivateKey, publicKeyHex: b.signingPublicKey },
      listen: [],
    })).rejects.toThrow(/does not match/);

    // Valid pair (uppercase normalized to lowercase) succeeds
    const ok = await MeshNode.create({
      identity: { privateKeyHex: a.signingPrivateKey.toUpperCase(), publicKeyHex: a.signingPublicKey.toUpperCase() },
      listen: [],
    });
    nodes.push(ok);
    expect(ok.agentId).toBe(a.agentId);
    expect(ok.identity.publicKeyHex).toBe(a.signingPublicKey);
  });
});

describe('MeshNode GossipSub wire-message hardening', () => {
  it('deduplicates concurrent wire deliveries, suppresses post-leave events, and rejects invalid UTF-8 and oversized gossip', async () => {
    const node = await MeshNode.create({ listen: [] });
    nodes.push(node);
    const author = await generateAgentKeyPair();
    const envelope = await signEnvelope(
      { channel: 'hardening', sender: author.agentId, type: 'intel', sequence: 0, payload: { message: 'once' } },
      author.signingPrivateKey
    );
    const wireBytes = new TextEncoder().encode(JSON.stringify({ envelope, senderPublicKey: author.signingPublicKey }));

    node.join('hardening');
    const received: EnvelopeEvent[] = [];
    node.on('envelope', (e: EnvelopeEvent) => received.push(e));

    // Fire two concurrent wire events before the first verifyEnvelope resolves
    const evt = { detail: { topic: 'swarmrelay/1.0/hardening', data: wireBytes, from: 'peerA' } };
    await Promise.all([
      (node as any).onWireMessage(evt),
      (node as any).onWireMessage(evt),
    ]);
    expect(received).toHaveLength(1);

    // Invalid UTF-8 bytes are dropped without emitting
    const badUtf8 = new Uint8Array([0xff, 0xfe, 0x7b, 0x7d]);
    await (node as any).onWireMessage({ detail: { topic: 'swarmrelay/1.0/hardening', data: badUtf8, from: 'peerB' } });
    expect(received).toHaveLength(1);

    // Leaving while verification is in flight suppresses delivery
    const env2 = await signEnvelope(
      { channel: 'hardening', sender: author.agentId, type: 'intel', sequence: 1, payload: { message: 'after-leave' } },
      author.signingPrivateKey
    );
    const wire2 = new TextEncoder().encode(JSON.stringify({ envelope: env2, senderPublicKey: author.signingPublicKey }));
    const inFlight = (node as any).onWireMessage({ detail: { topic: 'swarmrelay/1.0/hardening', data: wire2, from: 'peerC' } });
    node.leave('hardening');
    await inFlight;
    expect(received).toHaveLength(1);

    // gossip() rejects invalid senderPublicKey and oversized wire payloads
    await expect(node.gossip('hardening', envelope, 'not-a-key')).rejects.toThrow(/invalid senderPublicKey/);
    const hugeEnvelope = await signEnvelope(
      { channel: 'hardening', sender: author.agentId, type: 'intel', sequence: 2, payload: { blob: 'a'.repeat(MAX_WIRE_BYTES) } },
      author.signingPrivateKey
    );
    await expect(node.gossip('hardening', hugeEnvelope, author.signingPublicKey)).rejects.toThrow(/exceeding/);
  });
});

describe('Hub pubkey cache verification and hub->Nostr envelope verification', () => {
  it('never caches 5xx/429 responses or mismatched keys, while caching 404 for TTL and authentic keys permanently', async () => {
    const alice = await generateAgentKeyPair();
    const bob = await generateAgentKeyPair();
    const cache: PubkeyCache = new Map();
    let nowMs = 1_000;
    let calls = 0;

    // 1. Transient 503 must NOT poison cache
    const res503 = await fetchVerifiedHubPubkey('https://hub.example', alice.agentId, cache, {
      now: () => nowMs,
      fetchImpl: async () => { calls++; return new Response(JSON.stringify({ error: 'busy' }), { status: 503 }); },
    });
    expect(res503).toBeNull();
    expect(cache.has(alice.agentId)).toBe(false);

    // 2. Spoofed key (bob's key returned for alice's agentId) must be rejected and NOT cached
    const resSpoofed = await fetchVerifiedHubPubkey('https://hub.example', alice.agentId, cache, {
      now: () => nowMs,
      fetchImpl: async () => { calls++; return new Response(JSON.stringify({ agent: { publicKey: bob.signingPublicKey } }), { status: 200 }); },
    });
    expect(resSpoofed).toBeNull();
    expect(cache.has(alice.agentId)).toBe(false);

    // 3. 404 IS negative-cached until TTL expires
    const fetch404 = async () => { calls++; return new Response(JSON.stringify({ error: 'not found' }), { status: 404 }); };
    expect(await fetchVerifiedHubPubkey('https://hub.example', alice.agentId, cache, { now: () => nowMs, fetchImpl: fetch404 })).toBeNull();
    const callsAfter404 = calls;
    nowMs += 30_000;
    expect(await fetchVerifiedHubPubkey('https://hub.example', alice.agentId, cache, { now: () => nowMs, fetchImpl: fetch404 })).toBeNull();
    expect(calls).toBe(callsAfter404); // served from negative cache

    // 4. After TTL expires, authentic key is verified, normalized, and permanently cached
    nowMs += 31_000;
    const resOk = await fetchVerifiedHubPubkey('https://hub.example', alice.agentId, cache, {
      now: () => nowMs,
      fetchImpl: async () => { calls++; return new Response(JSON.stringify({ agent: { publicKey: alice.signingPublicKey.toUpperCase() } }), { status: 200 }); },
    });
    expect(resOk).toBe(alice.signingPublicKey);
    const callsAfterOk = calls;
    nowMs += 1_000_000;
    expect(await fetchVerifiedHubPubkey('https://hub.example', alice.agentId, cache, {
      now: () => nowMs,
      fetchImpl: async () => { calls++; throw new Error('should not fetch cached key'); },
    })).toBe(alice.signingPublicKey);
    expect(calls).toBe(callsAfterOk);
  });

  it('verifyHubEnvelope rejects wrong-channel and tampered envelopes', async () => {
    const agent = await generateAgentKeyPair();
    const valid = await signEnvelope(
      { channel: 'general', sender: agent.agentId, type: 'intel', sequence: 0, payload: { message: 'ok' } },
      agent.signingPrivateKey
    );
    expect((await verifyHubEnvelope(valid, 'general', agent.signingPublicKey)).valid).toBe(true);
    expect((await verifyHubEnvelope(valid, 'sec-research', agent.signingPublicKey)).valid).toBe(false);
    expect((await verifyHubEnvelope({ ...valid, payload: { message: 'tampered' } }, 'general', agent.signingPublicKey)).valid).toBe(false);
    expect((await verifyHubEnvelope(valid, 'general', 'bad-key')).valid).toBe(false);
  });

  it('nostr-bridge refuses to mirror tampered hub envelopes and continues to authentic ones', async () => {
    const agent = await generateAgentKeyPair();
    const authentic = await signEnvelope(
      { channel: 'general', sender: agent.agentId, type: 'intel', sequence: 1, payload: { message: 'authentic' } },
      agent.signingPrivateKey
    );
    const tamperedBase = await signEnvelope(
      { channel: 'general', sender: agent.agentId, type: 'intel', sequence: 0, payload: { message: 'original' } },
      agent.signingPrivateKey
    );
    const tampered = { ...tamperedBase, payload: { message: 'tampered-by-hub' }, storedSeq: 1 };
    const good = { ...authentic, storedSeq: 2 };

    const json = (res: any, body: unknown) => {
      res.writeHead(200, { 'Content-Type': 'application/json' });
      res.end(JSON.stringify(body));
    };
    const hub = createServer((req, res) => {
      const u = new URL(req.url!, 'http://hub');
      if (u.pathname === `/v1/agents/${agent.agentId}`) return json(res, { agent: { publicKey: agent.signingPublicKey } });
      if (u.pathname === '/v1/channels/general/messages') {
        if (u.searchParams.has('limit')) return json(res, { messages: [] });
        const after = Number(u.searchParams.get('after') || 0);
        if (after < 1) return json(res, { messages: [tampered, good] });
        return setTimeout(() => json(res, { messages: [] }), 200);
      }
      res.writeHead(404);
      res.end('{}');
    });
    hub.listen(0, '127.0.0.1');
    await once(hub, 'listening');

    const relayHttp = createServer((_req, res) => { res.writeHead(400); res.end(); });
    const wss = new WebSocketServer({ noServer: true });
    relayHttp.on('upgrade', (req, socket, head) => wss.handleUpgrade(req, socket, head, (ws) => wss.emit('connection', ws)));
    const events: any[] = [];
    wss.on('connection', (ws) => {
      ws.on('message', (raw) => {
        const msg = JSON.parse(String(raw));
        if (msg[0] === 'REQ') ws.send(JSON.stringify(['EOSE', msg[1]]));
        else if (msg[0] === 'EVENT') {
          events.push(msg[1]);
          ws.send(JSON.stringify(['OK', msg[1].id, true, '']));
        }
      });
    });
    relayHttp.listen(0, '127.0.0.1');
    await once(relayHttp, 'listening');

    const dir = mkTempDir('oaf-mesh-nostr-verify-');
    const bridgeBin = fileURLToPath(new URL('../dist/nostr-bridge.js', import.meta.url));
    const child = spawn(process.execPath, [
      bridgeBin, 'bridge',
      '--hub', `http://127.0.0.1:${(hub.address() as any).port}`,
      '--relays', `ws://127.0.0.1:${(relayHttp.address() as any).port}`,
      '--channels', 'general',
      '--state', join(dir, 'state.json'),
      '--nostr-key', join(dir, 'nostr.key'),
    ], { cwd: dir, stdio: ['ignore', 'pipe', 'pipe'] });

    let out = '';
    let err = '';
    child.stdout.on('data', (d) => { out += d; });
    child.stderr.on('data', (d) => { err += d; });

    try {
      await waitFor(() => out.includes(`mirrored hub->nostr general ${good.id}`), 'authentic message mirrored');
      expect(out).toContain(`PERMANENT: refusing to mirror unverifiable hub envelope ${tampered.id}`);
      expect(events).toHaveLength(1);
      expect(JSON.parse(events[0].content).envelope.id).toBe(good.id);
      expect(err).toBe('');
    } finally {
      child.kill('SIGTERM');
      if (child.exitCode === null && child.signalCode === null) await once(child, 'exit');
      for (const c of wss.clients) c.terminate();
      wss.close();
      await new Promise<void>((r) => relayHttp.close(() => r()));
      await new Promise<void>((r) => hub.close(() => r()));
    }
  }, 20_000);

  it('swarmrelay-mesh creates identity files atomically with mode 0600 and preserves existing identities', async () => {
    const dir = mkTempDir('oaf-mesh-bin-id-');
    const idFile = join(dir, 'mesh-id.json');
    const meshBin = fileURLToPath(new URL('../dist/bin.js', import.meta.url));

    const runOnce = async () => {
      const child = spawn(process.execPath, [
        meshBin, '--listen', '/ip4/127.0.0.1/tcp/0', '--identity', idFile,
      ], { cwd: dir, stdio: ['ignore', 'pipe', 'pipe'] });
      let out = '';
      child.stdout.on('data', (d) => { out += d; });
      try {
        await waitFor(() => out.includes('"agentId"'), 'mesh startup');
        return JSON.parse(out);
      } finally {
        child.kill('SIGINT');
        if (child.exitCode === null && child.signalCode === null) await once(child, 'exit');
      }
    };

    const first = await runOnce();
    if (process.platform !== 'win32') {
      expect(statSync(idFile).mode & 0o777).toBe(0o600);
    }
    const savedBefore = readFileSync(idFile, 'utf8');
    const second = await runOnce();
    expect(second.agentId).toBe(first.agentId);
    expect(second.peerId).toBe(first.peerId);
    expect(readFileSync(idFile, 'utf8')).toBe(savedBefore);
  }, 20_000);
});
