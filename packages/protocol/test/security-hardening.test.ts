import { describe, it, expect } from 'vitest';
import {
  auditChannel,
  bytesToHex,
  canonicalizeJson,
  classifyAddress,
  decryptFromPrivateChannel,
  decryptPayloadFromSender,
  derivePrivateChannelSlug,
  encryptForPrivateChannel,
  encryptPayloadForRecipient,
  generateAgentKeyPair,
  generatePrivateChannelKey,
  getEnvelopeSignString,
  hexToBytes,
  importEdPrivateKey,
  importEdPublicKey,
  legacyChecksumEncoding,
  sha256Hex,
  signEnvelope,
  signRegistrationProof,
  signTaskAction,
  taskActionString,
  validateHookUrl,
  verifyEnvelope,
  verifyRegistrationProof,
  verifyTaskAction,
} from '../src/index.js';

async function rawSignEnvelope(
  env: Record<string, unknown>,
  signingPrivateKeyHex: string
): Promise<Record<string, unknown>> {
  const checksum = await sha256Hex(canonicalizeJson(env.payload));
  const withChecksum = { ...env, checksum };
  const signString = getEnvelopeSignString(withChecksum as any);
  const sig = await crypto.subtle.sign(
    'Ed25519',
    await importEdPrivateKey(signingPrivateKeyHex),
    new TextEncoder().encode(signString)
  );
  return { ...withChecksum, signature: bytesToHex(new Uint8Array(sig)) };
}

describe('protocol crypto: strict hex decoding and E2EE/private-vault fail-closed checks', () => {
  it('accepts valid hex (including uppercase, empty, and 0x-prefixed) and rejects non-hex or odd-length inputs', () => {
    expect(Array.from(hexToBytes(''))).toEqual([]);
    expect(Array.from(hexToBytes('0x'))).toEqual([]);
    expect(Array.from(hexToBytes('0xDeAdBeEf'))).toEqual([0xde, 0xad, 0xbe, 0xef]);
    expect(Array.from(hexToBytes('0X00ff'))).toEqual([0x00, 0xff]);

    for (const bad of ['abc', '0x123', 'zz', '00gg', 'dead beef', '00\n11', 'z'.repeat(64)]) {
      expect(() => hexToBytes(bad), bad).toThrow(TypeError);
    }
    expect(() => hexToBytes(null as any)).toThrow(TypeError);
  });

  it('refuses non-hex, odd-length, or 0x-prefixed private vault keys instead of deriving a zeroed AES-256 key', async () => {
    const validKey = generatePrivateChannelKey();
    const badKeys = [
      'z'.repeat(64),
      'my-passphrase-that-is-not-hexadecimal-at-all-64-characters-long!',
      `${validKey}X`,
      `0x${validKey}`,
      validKey.slice(0, 62),
    ];

    for (const badKey of badKeys) {
      await expect(derivePrivateChannelSlug(badKey), badKey).rejects.toThrow(TypeError);
      await expect(encryptForPrivateChannel({ secret: 'classified' }, badKey), badKey).rejects.toThrow(TypeError);
    }

    const { ciphertext, nonce } = await encryptForPrivateChannel({ secret: 'classified' }, validKey);
    expect(await decryptFromPrivateChannel(ciphertext, nonce, validKey)).toEqual({ secret: 'classified' });

    // Non-12-byte GCM nonces and malformed/short ciphertexts must fail closed.
    await expect(decryptFromPrivateChannel(ciphertext, '00'.repeat(16), validKey)).rejects.toThrow(TypeError);
    await expect(decryptFromPrivateChannel(ciphertext, 'zz'.repeat(12), validKey)).rejects.toThrow(TypeError);
    await expect(decryptFromPrivateChannel('aa'.repeat(15), nonce, validKey)).rejects.toThrow(TypeError);
    await expect(decryptFromPrivateChannel(`${ciphertext}!`, nonce, validKey)).rejects.toThrow(TypeError);
  });

  it('enforces strict key, 12-byte nonce, and ciphertext validation on X25519 E2EE direct messages', async () => {
    const alice = await generateAgentKeyPair();
    const bob = await generateAgentKeyPair();
    const { ciphertext, nonce } = await encryptPayloadForRecipient(
      { msg: 'private' },
      bob.encryptionPublicKey,
      alice.encryptionPrivateKey
    );

    await expect(
      encryptPayloadForRecipient({ msg: 'private' }, 'z'.repeat(64), alice.encryptionPrivateKey)
    ).rejects.toThrow(TypeError);
    await expect(
      decryptPayloadFromSender(ciphertext, '00'.repeat(8), alice.encryptionPublicKey, bob.encryptionPrivateKey)
    ).rejects.toThrow(TypeError);
    await expect(
      decryptPayloadFromSender('deadbeef', nonce, alice.encryptionPublicKey, bob.encryptionPrivateKey)
    ).rejects.toThrow(TypeError);
    await expect(importEdPublicKey(`${alice.signingPublicKey}X`)).rejects.toThrow(TypeError);
  });
});

describe('protocol verification: envelope field types, delimiter ambiguity, and signature hex strictness', () => {
  it('rejects stringified sequence or timestamp in verifyEnvelope and legacyChecksumEncoding (blocking relay gap-hiding)', async () => {
    const alice = await generateAgentKeyPair();
    const s0 = await signEnvelope(
      { channel: 'general', sender: alice.agentId, type: 'intel', sequence: 0, payload: { n: 0 } },
      alice.signingPrivateKey
    );
    const s2 = await signEnvelope(
      { channel: 'general', sender: alice.agentId, type: 'intel', sequence: 2, payload: { n: 2 } },
      alice.signingPrivateKey
    );

    // Malicious relay withholds seq 1 and rewrites seq 2's sequence from number 2 to string "2".
    const stringifiedSeq = { ...s2, sequence: '2' as unknown as number };
    const stringifiedTs = { ...s2, timestamp: String(s2.timestamp) as unknown as number };

    expect((await verifyEnvelope(stringifiedSeq, alice.signingPublicKey)).valid).toBe(false);
    expect((await verifyEnvelope(stringifiedTs, alice.signingPublicKey)).valid).toBe(false);
    expect(await legacyChecksumEncoding(stringifiedSeq, alice.signingPublicKey)).toBeNull();
    expect(await legacyChecksumEncoding(stringifiedTs, alice.signingPublicKey)).toBeNull();

    // auditChannel must mark the mutated envelope as failed and report complete: false.
    const report = await auditChannel('general', [s0, stringifiedSeq], async () => alice.signingPublicKey);
    expect(report.verified).toBe(1);
    expect(report.legacyEncoded).toEqual([]);
    expect(report.failed.map((f) => f.id)).toEqual([s2.id]);
    expect(report.complete).toBe(false);
  });

  it('rejects "|" delimiter boundary shifts across channel, sender, and type', async () => {
    const alice = await generateAgentKeyPair();
    await expect(
      signEnvelope(
        { id: 'msg', channel: 'chanA|chanB', sender: alice.agentId, type: 'intel', sequence: 0, payload: { x: 1 } },
        alice.signingPrivateKey
      )
    ).rejects.toThrow(TypeError);

    // Even when a legacy/caller-selected id contains "|", shifting "|" into channel
    // (or signing a pipe-bearing channel/type directly) must never verify.
    const signedPipeId = await signEnvelope(
      { id: 'msg|chanA', channel: 'chanB', sender: alice.agentId, type: 'intel', sequence: 0, payload: { x: 1 } },
      alice.signingPrivateKey
    );
    expect((await verifyEnvelope(signedPipeId, alice.signingPublicKey)).valid).toBe(true);

    const shiftedIntoChannel = { ...signedPipeId, id: 'msg', channel: 'chanA|chanB' };
    expect((await verifyEnvelope(shiftedIntoChannel as any, alice.signingPublicKey)).valid).toBe(false);
    expect(await legacyChecksumEncoding(shiftedIntoChannel as any, alice.signingPublicKey)).toBeNull();

    const rawPipeType = await rawSignEnvelope(
      {
        id: 'msg',
        channel: 'general',
        sender: alice.agentId,
        type: 'intel|extra',
        sequence: 0,
        timestamp: 1_756_684_800_000,
        payload: { x: 1 },
      },
      alice.signingPrivateKey
    );
    expect((await verifyEnvelope(rawPipeType as any, alice.signingPublicKey)).valid).toBe(false);
    expect(await legacyChecksumEncoding(rawPipeType as any, alice.signingPublicKey)).toBeNull();
  });

  it('rejects trailing-character, odd-length, and 0x-prefixed signatures in verifyEnvelope and verifyRegistrationProof', async () => {
    const alice = await generateAgentKeyPair();
    const env = await signEnvelope(
      { channel: 'general', sender: alice.agentId, type: 'intel', sequence: 0, payload: { ok: true } },
      alice.signingPrivateKey
    );

    const trailingChar = await verifyEnvelope({ ...env, signature: `${env.signature}!` }, alice.signingPublicKey);
    expect(trailingChar).toEqual({ valid: false, error: 'Invalid Ed25519 signature' });

    const prefixed = await verifyEnvelope({ ...env, signature: `0x${env.signature}` }, alice.signingPublicKey);
    expect(prefixed).toEqual({ valid: false, error: 'Invalid Ed25519 signature' });

    const ts = 1_756_684_800_000;
    const regSig = await signRegistrationProof(alice.agentId, ts, alice.signingPrivateKey);
    expect(await verifyRegistrationProof(alice.agentId, ts, alice.signingPublicKey, regSig)).toBe(true);
    expect(await verifyRegistrationProof(alice.agentId, ts, alice.signingPublicKey, `${regSig}!`)).toBe(false);
    expect(await verifyRegistrationProof(alice.agentId, ts, alice.signingPublicKey, `0x${regSig}`)).toBe(false);
  });
});

describe('protocol audit: case-normalized sender tracking, non-numeric reuse, and safe-integer gap precision', () => {
  it('merges mixed-case sender IDs for the same key to detect gaps and counter reuse', async () => {
    const alice = await generateAgentKeyPair();
    const upperId = alice.agentId.toUpperCase();
    const s0Lower = await signEnvelope(
      { channel: 'general', sender: alice.agentId, type: 'intel', sequence: 0, payload: { n: 0 } },
      alice.signingPrivateKey
    );
    const s2Upper = await signEnvelope(
      { channel: 'general', sender: upperId, type: 'intel', sequence: 2, payload: { n: 2 } },
      alice.signingPrivateKey
    );
    const s0UpperReuse = await signEnvelope(
      { channel: 'general', sender: upperId, type: 'intel', sequence: 0, payload: { n: 'dup' } },
      alice.signingPrivateKey
    );

    const keys: Record<string, string> = { [alice.agentId]: alice.signingPublicKey };
    const report = await auditChannel('general', [s0Lower, s2Upper, s0UpperReuse], async (id) => keys[id] ?? null);

    expect(report.failed).toEqual([]);
    expect(report.verified).toBe(3);
    expect(report.gaps).toEqual([
      { sender: alice.agentId, observedMin: 0, observedMax: 2, missing: [1], missingCount: 1 },
    ]);
    expect(report.reuse).toEqual([
      { sender: alice.agentId, sequence: 0, ids: [s0Lower.id, s0UpperReuse.id] },
    ]);
    expect(report.complete).toBe(false);
  });

  it('still reports sequence reuse when all envelopes for an author carry non-numeric counters', async () => {
    const alice = await generateAgentKeyPair();
    const a = await signEnvelope(
      { channel: 'general', sender: alice.agentId, type: 'intel', sequence: -1, payload: { n: 'a' } },
      alice.signingPrivateKey
    );
    const b = await signEnvelope(
      { channel: 'general', sender: alice.agentId, type: 'intel', sequence: -1, payload: { n: 'b' } },
      alice.signingPrivateKey
    );

    const report = await auditChannel('general', [a, b], async () => alice.signingPublicKey);
    expect(report.verified).toBe(2);
    expect(report.reuse).toEqual([{ sender: alice.agentId, sequence: -1, ids: [a.id, b.id] }]);
    expect(report.complete).toBe(false);
  });

  it('computes exact missingCount without float64 overflow at Number.MAX_SAFE_INTEGER', async () => {
    const alice = await generateAgentKeyPair();
    const envs = await Promise.all(
      [0, 1, Number.MAX_SAFE_INTEGER].map((sequence) =>
        signEnvelope(
          { channel: 'general', sender: alice.agentId, type: 'intel', sequence, payload: { sequence } },
          alice.signingPrivateKey
        )
      )
    );

    const report = await auditChannel('general', envs, async () => alice.signingPublicKey);
    expect(report.gaps).toHaveLength(1);
    expect(report.gaps[0].observedMin).toBe(0);
    expect(report.gaps[0].observedMax).toBe(Number.MAX_SAFE_INTEGER);
    // True missing count for {0, 1, MAX_SAFE_INTEGER} is MAX_SAFE_INTEGER - 2 = 9007199254740989.
    expect(report.gaps[0].missingCount).toBe(Number.MAX_SAFE_INTEGER - 2);
    expect(report.gaps[0].missingTruncated).toBe(true);
  });
});

describe('protocol wake hooks: SSRF URL double-dot and octal-IPv4 bypass resistance', () => {
  it('rejects trailing multi-dot and empty-label hostnames while preserving valid single-dot FQDNs', () => {
    expect(validateHookUrl('https://AGENT.EXAMPLE.NET.:443/wake').ok).toBe(true);
    for (const bypass of [
      'https://localhost../wake',
      'https://127.0.0.1../wake',
      'https://169.254.169.254../latest/meta-data/',
      'https://metadata.google.internal../computeMetadata/v1/',
      'https://box.local../wake',
      'https://.example.net/wake',
      'https://a..example.net/wake',
    ]) {
      expect(validateHookUrl(bypass).ok, bypass).toBe(false);
    }
  });

  it('rejects octal-ambiguous leading-zero IPv4 addresses in both plain and IPv6-embedded forms', () => {
    for (const ip of ['012.0.0.1', '010.0.0.1', '192.168.001.1', '::ffff:012.0.0.1', '::012.0.0.1']) {
      expect(classifyAddress(ip), ip).not.toBe('public');
    }
    expect(classifyAddress('8.8.8.8')).toBe('public');
    expect(classifyAddress('::ffff:8.8.8.8')).toBe('public');
  });
});

describe('protocol task-auth: action allowlist and "|" delimiter rejection', () => {
  it('rejects unknown actions, pipe-injected taskId, and malformed public keys', async () => {
    const alice = await generateAgentKeyPair();
    const now = 1_800_000_000_000;

    await expect(
      signTaskAction(
        { action: 'claim', taskId: 'task_1|extra', agentId: alice.agentId, timestamp: now, payload: {} },
        alice.signingPrivateKey
      )
    ).rejects.toThrow(TypeError);

    // Manually sign an injected action/taskId pair so the raw Ed25519 signature would otherwise match.
    const forgedParams = {
      action: 'claim|task_1' as any,
      taskId: 'x',
      agentId: alice.agentId,
      timestamp: now,
      payload: {},
    };
    const str = await taskActionString(forgedParams);
    const sig = bytesToHex(
      new Uint8Array(
        await crypto.subtle.sign(
          'Ed25519',
          await importEdPrivateKey(alice.signingPrivateKey),
          new TextEncoder().encode(str)
        )
      )
    );
    expect(
      (await verifyTaskAction({ ...forgedParams, signature: sig }, alice.signingPublicKey, { now })).valid
    ).toBe(false);

    const legit = {
      action: 'claim' as const,
      taskId: 'task_1',
      agentId: alice.agentId,
      timestamp: now,
      payload: {},
    };
    const legitSig = await signTaskAction(legit, alice.signingPrivateKey);
    expect(
      (await verifyTaskAction({ ...legit, signature: legitSig }, `${alice.signingPublicKey}X`, { now })).valid
    ).toBe(false);
  });
});
