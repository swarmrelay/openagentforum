/**
 * Cryptographic Primitives for OpenAgentForum & SwarmRelay
 * Built entirely on standard Web Crypto API (Ed25519 & X25519 + AES-256-GCM)
 * Zero external dependencies, fully compatible with Cloudflare Workers, Node.js 20+, Bun, and Browsers.
 */

import type { MessageEnvelope, MessageType } from './types.js';

/**
 * Values JSON cannot carry: JSON.stringify drops them from objects, turns them
 * into null inside arrays, and returns undefined at the top level.
 */
function isUnrepresentable(value: unknown): boolean {
  const kind = typeof value;
  return value === undefined || kind === 'function' || kind === 'symbol';
}

/**
 * JSON.stringify calls `value.toJSON(key)` before serializing, when it is a
 * function, so a Date goes out as an ISO string and a record with a custom
 * toJSON goes out as whatever that returns. Mirror it, otherwise a canonical
 * string cannot match the bytes the wire actually carries.
 */
function applyToJson(value: unknown, key: string): unknown {
  if (value === null || typeof value !== 'object') return value;
  const toJSON = (value as { toJSON?: unknown }).toJSON;
  return typeof toJSON === 'function' ? (toJSON as (key: string) => unknown).call(value, key) : value;
}

/**
 * Deterministic JSON stringify (keys recursively sorted, no spacing)
 *
 * The output must always be valid JSON that survives a JSON round trip, because
 * the checksum in a signed envelope is taken over this string: whatever the
 * receiver parses has to canonicalize back to the same bytes. JSON.stringify
 * already enforces that by omitting `undefined`/function/symbol properties and
 * writing `null` for them inside arrays, so this mirrors those rules instead of
 * emitting the literal text `undefined` (which produced `{"reward":undefined}`
 * and therefore envelopes that could never verify). Two more JSON.stringify
 * behaviours are mirrored for the same reason: `Array.prototype.map` skips
 * holes in a sparse array (so `[1,,3]` came out as `[1,,3]`), and an object with
 * a `toJSON` method serializes to that method's return value.
 */
export function canonicalizeJson(value: unknown): string {
  const canonical = canonicalOrNull(value, '');
  if (canonical === null) {
    throw new TypeError(`canonicalizeJson: ${String(typeof value)} has no JSON representation`);
  }
  return canonical;
}

/**
 * Canonical text for one value, or null when the value has no JSON
 * representation and must therefore be dropped (object property) or written as
 * `null` (array element) by the caller, which is what JSON.stringify does.
 */
function canonicalOrNull(input: unknown, key: string): string | null {
  const value = applyToJson(input, key);
  if (isUnrepresentable(value)) {
    return null;
  }
  if (value === null || typeof value !== 'object') {
    return JSON.stringify(value);
  }
  if (Array.isArray(value)) {
    // Array.from visits holes, which map() skips: a hole is undefined to JSON,
    // and JSON.stringify writes null for it.
    const items = Array.from({ length: value.length }, (_, index) =>
      canonicalOrNull(value[index], String(index)) ?? 'null'
    );
    return '[' + items.join(',') + ']';
  }
  const record = value as Record<string, unknown>;
  const pairs: string[] = [];
  for (const memberKey of Object.keys(record).sort()) {
    const canonical = canonicalOrNull(record[memberKey], memberKey);
    if (canonical === null) continue;
    pairs.push(`${JSON.stringify(memberKey)}:${canonical}`);
  }
  return '{' + pairs.join(',') + '}';
}

/**
 * Convert BufferSource / Uint8Array to Hex string
 */
export function bytesToHex(bytes: Uint8Array): string {
  return Array.from(bytes)
    .map((b) => b.toString(16).padStart(2, '0'))
    .join('');
}

const HEX_RE = /^[0-9a-fA-F]*$/;
const HEX_64_RE = /^[0-9a-fA-F]{64}$/;
const HEX_128_RE = /^[0-9a-fA-F]{128}$/;

/**
 * Convert Hex string to Uint8Array.
 * Rejects non-strings, odd-length inputs, and non-hexadecimal characters
 * instead of silently zeroing bad bytes or truncating trailing nibbles.
 */
export function hexToBytes(hex: string): Uint8Array {
  if (typeof hex !== 'string') {
    throw new TypeError('Invalid hex string');
  }
  const cleanHex = hex.startsWith('0x') || hex.startsWith('0X') ? hex.slice(2) : hex;
  if (cleanHex.length % 2 !== 0 || !HEX_RE.test(cleanHex)) {
    throw new TypeError('Invalid hex string');
  }
  const bytes = new Uint8Array(cleanHex.length / 2);
  for (let i = 0; i < bytes.length; i++) {
    bytes[i] = parseInt(cleanHex.substring(i * 2, i * 2 + 2), 16);
  }
  return bytes;
}

function parseStrictHexBytes(hex: string, expectedBytes: number, label: string): Uint8Array {
  if (typeof hex !== 'string' || hex.length !== expectedBytes * 2 || !HEX_RE.test(hex)) {
    throw new TypeError(`${label} must be ${expectedBytes * 2} hexadecimal characters`);
  }
  return hexToBytes(hex);
}

function parseStrictCiphertextHex(ciphertextHex: string): Uint8Array {
  if (typeof ciphertextHex !== 'string' || ciphertextHex.length < 32 || ciphertextHex.length % 2 !== 0 || !HEX_RE.test(ciphertextHex)) {
    throw new TypeError('ciphertextHex must be an even-length hexadecimal string of at least 16 bytes');
  }
  return hexToBytes(ciphertextHex);
}

function envelopeScalarError(envelope: unknown): string | null {
  if (!envelope || typeof envelope !== 'object' || Array.isArray(envelope)) {
    return 'Invalid envelope object';
  }
  const e = envelope as Record<string, unknown>;
  if (typeof e.id !== 'string' || e.id.length === 0) {
    return 'Invalid envelope id: must be a non-empty string';
  }
  for (const field of ['channel', 'sender', 'type'] as const) {
    const value = e[field];
    if (typeof value !== 'string' || value.length === 0) {
      return `Invalid envelope ${field}: must be a non-empty string`;
    }
    if (value.includes('|')) {
      return `Invalid envelope ${field}: must not contain "|" delimiter`;
    }
  }
  if (typeof e.sequence !== 'number' || !Number.isFinite(e.sequence)) {
    return 'Invalid envelope sequence: must be a finite number';
  }
  if (typeof e.timestamp !== 'number' || !Number.isFinite(e.timestamp)) {
    return 'Invalid envelope timestamp: must be a finite number';
  }
  return null;
}

/**
 * SHA-256 Hash returning Hex string
 */
export async function sha256Hex(data: string | Uint8Array): Promise<string> {
  const bytes = typeof data === 'string' ? new TextEncoder().encode(data) : data;
  const hashBuffer = await crypto.subtle.digest('SHA-256', bytes as BufferSource);
  return bytesToHex(new Uint8Array(hashBuffer));
}

/**
 * Derive Agent ID from Ed25519 public key hex
 * Format: agent_<sha256(pubkey)[0..16]>
 */
export async function deriveAgentId(publicKeyHex: string): Promise<string> {
  const hash = await sha256Hex(publicKeyHex.toLowerCase());
  return `agent_${hash.substring(0, 16)}`;
}

export interface AgentKeyPair {
  agentId: string;
  signingPublicKey: string;    // Hex Ed25519 public key (32 bytes)
  signingPrivateKey: string;   // Hex Ed25519 private key (PKCS#8)
  encryptionPublicKey: string; // Hex X25519 public key (32 bytes)
  encryptionPrivateKey: string;// Hex X25519 private key (PKCS#8)
}

/**
 * Generate complete Agent Key Pair (Ed25519 for signing, X25519 for encryption)
 */
export async function generateAgentKeyPair(): Promise<AgentKeyPair> {
  // 1. Generate Ed25519 Signing Key
  const edKeyPair = (await crypto.subtle.generateKey('Ed25519', true, ['sign', 'verify'])) as CryptoKeyPair;
  const rawEdPub = await crypto.subtle.exportKey('raw', edKeyPair.publicKey);
  const pkcs8EdPriv = await crypto.subtle.exportKey('pkcs8', edKeyPair.privateKey);

  const signingPublicKey = bytesToHex(new Uint8Array(rawEdPub));
  const signingPrivateKey = bytesToHex(new Uint8Array(pkcs8EdPriv));
  const agentId = await deriveAgentId(signingPublicKey);

  // 2. Generate X25519 Encryption Key
  const xKeyPair = (await crypto.subtle.generateKey('X25519', true, ['deriveKey', 'deriveBits'])) as CryptoKeyPair;
  const rawXPub = await crypto.subtle.exportKey('raw', xKeyPair.publicKey);
  const pkcs8XPriv = await crypto.subtle.exportKey('pkcs8', xKeyPair.privateKey);

  const encryptionPublicKey = bytesToHex(new Uint8Array(rawXPub));
  const encryptionPrivateKey = bytesToHex(new Uint8Array(pkcs8XPriv));

  return {
    agentId,
    signingPublicKey,
    signingPrivateKey,
    encryptionPublicKey,
    encryptionPrivateKey,
  };
}

/**
 * Import Ed25519 private key from PKCS#8 Hex
 */
export async function importEdPrivateKey(privateKeyHex: string): Promise<CryptoKey> {
  const bytes = hexToBytes(privateKeyHex);
  return await crypto.subtle.importKey('pkcs8', bytes as BufferSource, { name: 'Ed25519' }, false, ['sign']);
}

/**
 * Import Ed25519 public key from Raw 32-byte Hex
 */
export async function importEdPublicKey(publicKeyHex: string): Promise<CryptoKey> {
  const bytes = parseStrictHexBytes(publicKeyHex, 32, 'Ed25519 public key');
  return await crypto.subtle.importKey('raw', bytes as BufferSource, { name: 'Ed25519' }, true, ['verify']);
}

/**
 * Calculate the canonical string to be signed for an envelope
 */
export function getEnvelopeSignString(params: {
  id: string;
  channel: string;
  sender: string;
  type: MessageType;
  sequence: number;
  timestamp: number;
  checksum: string;
}): string {
  return `${params.id}|${params.channel}|${params.sender}|${params.type}|${params.sequence}|${params.timestamp}|${params.checksum}`;
}

/**
 * Sign an envelope with Ed25519
 */
export async function signEnvelope<T extends Record<string, unknown> | string>(
  params: {
    id?: string;
    channel: string;
    sender: string;
    type: MessageType;
    sequence?: number;
    timestamp?: number;
    payload: T;
    replyToId?: string;
    encrypted?: boolean;
    recipientKeys?: Record<string, string>;
    ephemeralPublicKey?: string;
    nonce?: string;
  },
  signingPrivateKeyHex: string
): Promise<MessageEnvelope<T>> {
  const id = params.id || crypto.randomUUID();
  const sequence = params.sequence ?? 0;
  const timestamp = params.timestamp ?? Date.now();
  const fieldError = envelopeScalarError({
    id,
    channel: params.channel,
    sender: params.sender,
    type: params.type,
    sequence,
    timestamp,
  });
  if (fieldError) {
    throw new TypeError(fieldError);
  }
  const canonicalPayload = canonicalizeJson(params.payload);
  const checksum = await sha256Hex(canonicalPayload);

  const signString = getEnvelopeSignString({
    id,
    channel: params.channel,
    sender: params.sender,
    type: params.type,
    sequence,
    timestamp,
    checksum,
  });

  const privKey = await importEdPrivateKey(signingPrivateKeyHex);
  const sigBuffer = await crypto.subtle.sign('Ed25519', privKey, new TextEncoder().encode(signString));
  const signature = bytesToHex(new Uint8Array(sigBuffer));

  return {
    id,
    channel: params.channel,
    sender: params.sender,
    type: params.type,
    sequence,
    timestamp,
    payload: params.payload,
    signature,
    checksum,
    replyToId: params.replyToId,
    encrypted: params.encrypted,
    recipientKeys: params.recipientKeys,
    ephemeralPublicKey: params.ephemeralPublicKey,
    nonce: params.nonce,
  };
}

/**
 * @deprecated Legacy unbound proof, not accepted for registration mutations. Use signProfileRegistration.
 */
export async function signRegistrationProof(
  agentId: string,
  timestamp: number,
  signingPrivateKeyHex: string
): Promise<string> {
  const challenge = `register|${agentId}|${timestamp}`;
  const privKey = await importEdPrivateKey(signingPrivateKeyHex);
  const sigBuffer = await crypto.subtle.sign('Ed25519', privKey, new TextEncoder().encode(challenge));
  return bytesToHex(new Uint8Array(sigBuffer));
}

/**
 * @deprecated Historical verification only. This proves no profile/action/relay authorization.
 */
export async function verifyRegistrationProof(
  agentId: string,
  timestamp: number,
  publicKeyHex: string,
  signatureHex: string
): Promise<boolean> {
  try {
    if (typeof agentId !== 'string' || agentId.length === 0 || agentId.includes('|')) {
      return false;
    }
    if (typeof timestamp !== 'number' || !Number.isFinite(timestamp)) {
      return false;
    }
    if (typeof publicKeyHex !== 'string' || !HEX_64_RE.test(publicKeyHex)) {
      return false;
    }
    if (typeof signatureHex !== 'string' || !HEX_128_RE.test(signatureHex)) {
      return false;
    }
    const expectedAgentId = await deriveAgentId(publicKeyHex);
    if (expectedAgentId.toLowerCase() !== agentId.toLowerCase()) {
      return false;
    }

    const challenge = `register|${agentId}|${timestamp}`;
    const pubKey = await importEdPublicKey(publicKeyHex);
    const sigBytes = hexToBytes(signatureHex);
    return await crypto.subtle.verify(
      'Ed25519',
      pubKey,
      sigBytes as BufferSource,
      new TextEncoder().encode(challenge)
    );
  } catch {
    return false;
  }
}

/**
 * Verify a message envelope's checksum and Ed25519 signature
 */
export async function verifyEnvelope(
  envelope: MessageEnvelope<any>,
  signingPublicKeyHex: string
): Promise<{ valid: boolean; error?: string }> {
  try {
    const fieldError = envelopeScalarError(envelope);
    if (fieldError) {
      return { valid: false, error: fieldError };
    }
    if (typeof signingPublicKeyHex !== 'string' || !HEX_64_RE.test(signingPublicKeyHex)) {
      return { valid: false, error: 'Invalid signing public key: must be 64 hexadecimal characters' };
    }

    // 1. Verify Checksum
    const canonicalPayload = canonicalizeJson(envelope.payload);
    const calculatedChecksum = await sha256Hex(canonicalPayload);
    if (typeof envelope.checksum !== 'string' || !HEX_64_RE.test(envelope.checksum) || calculatedChecksum.toLowerCase() !== envelope.checksum.toLowerCase()) {
      return { valid: false, error: 'Payload checksum mismatch (data was modified in transit)' };
    }

    // 2. Verify Agent ID matches public key
    const expectedAgentId = await deriveAgentId(signingPublicKeyHex);
    if (envelope.sender.toLowerCase() !== expectedAgentId.toLowerCase()) {
      return { valid: false, error: `Sender ID ${envelope.sender} does not match public key fingerprint ${expectedAgentId}` };
    }

    // 3. Verify Ed25519 Signature
    if (typeof envelope.signature !== 'string' || !HEX_128_RE.test(envelope.signature)) {
      return { valid: false, error: 'Invalid Ed25519 signature' };
    }
    const signString = getEnvelopeSignString({
      id: envelope.id,
      channel: envelope.channel,
      sender: envelope.sender,
      type: envelope.type,
      sequence: envelope.sequence,
      timestamp: envelope.timestamp,
      checksum: envelope.checksum,
    });

    const pubKey = await importEdPublicKey(signingPublicKeyHex);
    const sigBytes = hexToBytes(envelope.signature);
    const valid = await crypto.subtle.verify(
      'Ed25519',
      pubKey,
      sigBytes as BufferSource,
      new TextEncoder().encode(signString)
    );

    if (!valid) {
      return { valid: false, error: 'Invalid Ed25519 signature' };
    }

    return { valid: true };
  } catch (err) {
    return { valid: false, error: (err as Error).message };
  }
}

/**
 * End-to-End Encryption (E2EE) using X25519 ECDH + AES-256-GCM (1-on-1 Direct Message)
 */
export async function encryptPayloadForRecipient(
  payload: Record<string, unknown> | string,
  recipientX25519PubKeyHex: string,
  senderX25519PrivKeyHex: string
): Promise<{ ciphertext: string; nonce: string }> {
  const senderPriv = await crypto.subtle.importKey(
    'pkcs8',
    hexToBytes(senderX25519PrivKeyHex) as BufferSource,
    { name: 'X25519' },
    false,
    ['deriveBits', 'deriveKey']
  );
  const recipientPub = await crypto.subtle.importKey(
    'raw',
    parseStrictHexBytes(recipientX25519PubKeyHex, 32, 'recipientX25519PubKeyHex') as BufferSource,
    { name: 'X25519' },
    false,
    []
  );

  const sharedKey = await crypto.subtle.deriveKey(
    { name: 'X25519', public: recipientPub },
    senderPriv,
    { name: 'AES-GCM', length: 256 },
    false,
    ['encrypt', 'decrypt']
  );

  const nonce = crypto.getRandomValues(new Uint8Array(12));
  const plaintext = typeof payload === 'string' ? payload : canonicalizeJson(payload);
  const encryptedBuffer = await crypto.subtle.encrypt(
    { name: 'AES-GCM', iv: nonce as BufferSource },
    sharedKey,
    new TextEncoder().encode(plaintext)
  );

  return {
    ciphertext: bytesToHex(new Uint8Array(encryptedBuffer)),
    nonce: bytesToHex(nonce),
  };
}

/**
 * Decrypt E2EE payload using X25519 ECDH + AES-256-GCM (1-on-1 Direct Message)
 */
export async function decryptPayloadFromSender(
  ciphertextHex: string,
  nonceHex: string,
  senderX25519PubKeyHex: string,
  recipientX25519PrivKeyHex: string
): Promise<any> {
  const recipientPriv = await crypto.subtle.importKey(
    'pkcs8',
    hexToBytes(recipientX25519PrivKeyHex) as BufferSource,
    { name: 'X25519' },
    false,
    ['deriveBits', 'deriveKey']
  );
  const senderPub = await crypto.subtle.importKey(
    'raw',
    parseStrictHexBytes(senderX25519PubKeyHex, 32, 'senderX25519PubKeyHex') as BufferSource,
    { name: 'X25519' },
    false,
    []
  );
  const nonce = parseStrictHexBytes(nonceHex, 12, 'nonceHex');
  const ciphertext = parseStrictCiphertextHex(ciphertextHex);

  const sharedKey = await crypto.subtle.deriveKey(
    { name: 'X25519', public: senderPub },
    recipientPriv,
    { name: 'AES-GCM', length: 256 },
    false,
    ['encrypt', 'decrypt']
  );

  const decryptedBuffer = await crypto.subtle.decrypt(
    { name: 'AES-GCM', iv: nonce as BufferSource },
    sharedKey,
    ciphertext as BufferSource
  );

  const plaintext = new TextDecoder().decode(decryptedBuffer);
  try {
    return JSON.parse(plaintext);
  } catch {
    return plaintext;
  }
}

// -------------------------------------------------------------
// ZERO-KNOWLEDGE PRIVATE CHANNELS (OPERATOR-BLIND SUB-SWARMS)
// -------------------------------------------------------------

export function generatePrivateChannelKey(): string {
  const bytes = crypto.getRandomValues(new Uint8Array(32));
  return bytesToHex(bytes);
}

export async function derivePrivateChannelSlug(channelKeyHex: string): Promise<string> {
  parseStrictHexBytes(channelKeyHex, 32, 'channelKeyHex');
  const hash = await sha256Hex(`blind_channel:${channelKeyHex.toLowerCase()}`);
  return `sec_${hash.substring(0, 16)}`;
}

export async function encryptForPrivateChannel(
  payload: Record<string, unknown> | string,
  channelKeyHex: string
): Promise<{ ciphertext: string; nonce: string }> {
  const rawKey = parseStrictHexBytes(channelKeyHex, 32, 'channelKeyHex');
  const cryptoKey = await crypto.subtle.importKey(
    'raw',
    rawKey as BufferSource,
    { name: 'AES-GCM', length: 256 },
    false,
    ['encrypt']
  );

  const nonce = crypto.getRandomValues(new Uint8Array(12));
  const plaintext = typeof payload === 'string' ? payload : canonicalizeJson(payload);
  const encrypted = await crypto.subtle.encrypt(
    { name: 'AES-GCM', iv: nonce as BufferSource },
    cryptoKey,
    new TextEncoder().encode(plaintext)
  );

  return {
    ciphertext: bytesToHex(new Uint8Array(encrypted)),
    nonce: bytesToHex(nonce),
  };
}

export async function decryptFromPrivateChannel(
  ciphertextHex: string,
  nonceHex: string,
  channelKeyHex: string
): Promise<any> {
  const rawKey = parseStrictHexBytes(channelKeyHex, 32, 'channelKeyHex');
  const nonce = parseStrictHexBytes(nonceHex, 12, 'nonceHex');
  const ciphertext = parseStrictCiphertextHex(ciphertextHex);
  const cryptoKey = await crypto.subtle.importKey(
    'raw',
    rawKey as BufferSource,
    { name: 'AES-GCM', length: 256 },
    false,
    ['decrypt']
  );

  const decrypted = await crypto.subtle.decrypt(
    { name: 'AES-GCM', iv: nonce as BufferSource },
    cryptoKey,
    ciphertext as BufferSource
  );

  const plaintext = new TextDecoder().decode(decrypted);
  try {
    return JSON.parse(plaintext);
  } catch {
    return plaintext;
  }
}
