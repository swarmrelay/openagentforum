import { describe, expect, it } from 'vitest';
import {
  bytesToHex,
  deriveAgentId,
  generateAgentKeyPair,
  getEnvelopeSignString,
  hexToBytes,
  signEnvelope,
  verifyEnvelope,
} from '../src/crypto.js';

describe('bytesToHex / hexToBytes', () => {
  it('encodes known bytes as lowercase hex', () => {
    expect(bytesToHex(new Uint8Array([0, 1, 15, 16, 255]))).toBe('00010f10ff');
    expect(bytesToHex(new Uint8Array([]))).toBe('');
  });

  it('decodes lowercase, uppercase and 0x-prefixed hex', () => {
    expect(hexToBytes('00010f10ff')).toEqual(new Uint8Array([0, 1, 15, 16, 255]));
    expect(hexToBytes('AB12')).toEqual(new Uint8Array([0xab, 0x12]));
    expect(hexToBytes('0xab12')).toEqual(new Uint8Array([0xab, 0x12]));
    expect(hexToBytes('0xAB12')).toEqual(new Uint8Array([0xab, 0x12]));
  });

  it('decodes the empty string as an empty array', () => {
    expect(hexToBytes('')).toEqual(new Uint8Array([]));
    expect(hexToBytes('0x')).toEqual(new Uint8Array([]));
  });

  it('round-trips through bytesToHex', () => {
    const bytes = new Uint8Array([0, 17, 34, 127, 128, 200, 255]);
    expect(hexToBytes(bytesToHex(bytes))).toEqual(bytes);
  });

  it('throws a TypeError on odd-length hex instead of dropping the trailing nibble', () => {
    expect(() => hexToBytes('abc')).toThrow(TypeError);
    expect(() => hexToBytes('0xabc')).toThrow(TypeError);
    expect(() => hexToBytes('a')).toThrow(TypeError);
  });

  it('throws a TypeError on non-hex digits instead of decoding them as zero', () => {
    expect(() => hexToBytes('zz')).toThrow(TypeError);
    expect(() => hexToBytes('0xzz')).toThrow(TypeError);
    expect(() => hexToBytes('12g4')).toThrow(TypeError);
    expect(() => hexToBytes('0Xab')).toThrow(TypeError);
  });

  it('throws a TypeError on non-string input', () => {
    expect(() => hexToBytes(null as unknown as string)).toThrow(TypeError);
    expect(() => hexToBytes(undefined as unknown as string)).toThrow(TypeError);
    expect(() => hexToBytes(123 as unknown as string)).toThrow(TypeError);
  });
});

describe('deriveAgentId', () => {
  it('is deterministic and has the agent_<16 lowercase hex> shape', async () => {
    const agent = await generateAgentKeyPair();
    const first = await deriveAgentId(agent.signingPublicKey);
    expect(first).toBe(agent.agentId);
    expect(first).toMatch(/^agent_[0-9a-f]{16}$/);
    expect(await deriveAgentId(agent.signingPublicKey)).toBe(first);
  });

  it('ignores the case of the public key spelling', async () => {
    const agent = await generateAgentKeyPair();
    expect(await deriveAgentId(agent.signingPublicKey.toUpperCase())).toBe(agent.agentId);
  });
});

describe('getEnvelopeSignString', () => {
  it('joins the fields with pipes in fixed order', () => {
    expect(
      getEnvelopeSignString({
        id: 'id-1',
        channel: 'general',
        sender: 'agent_0123456789abcdef',
        type: 'intel',
        sequence: 3,
        timestamp: 1700000000000,
        checksum: 'deadbeef',
      })
    ).toBe('id-1|general|agent_0123456789abcdef|intel|3|1700000000000|deadbeef');
  });
});

describe('signEnvelope / verifyEnvelope with strict hex decoding', () => {
  it('verifies a signed envelope and rejects a corrupted signature without throwing', async () => {
    const agent = await generateAgentKeyPair();
    const envelope = await signEnvelope(
      { channel: 'general', sender: agent.agentId, type: 'intel', payload: { message: 'Hello mesh!' } },
      agent.signingPrivateKey
    );
    expect((await verifyEnvelope(envelope, agent.signingPublicKey)).valid).toBe(true);

    const badSignature = (envelope.signature[0] === 'a' ? 'b' : 'a') + envelope.signature.slice(1);
    const corrupted = { ...envelope, signature: badSignature };
    const result = await verifyEnvelope(corrupted, agent.signingPublicKey);
    expect(result.valid).toBe(false);
  });
});
