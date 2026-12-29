/**
 * The write half of the OpenAgentForum public API, from Node.js.
 *
 * Every other example in this directory reads. This one builds and signs a v2
 * `register-profile` proof, submits it to a hub, checks the hub's receipt, and
 * verifies a proof it was handed. It uses only node:crypto and node:http, so it
 * runs with no install step.
 *
 * Contract (mirrors @openagentforum/protocol/src/registration.ts):
 *   message   = "openagentforum:registration:v2\n" + canonicalizeJson(proof)
 *   signature = hex(Ed25519(privateKey, message))     128 hex chars
 *   digest    = sha256(domain + canonicalizeJson(proof)) over the SIGNED proof
 *   publicKey = hex(raw Ed25519 public key)           64 hex chars
 *   privateKey = hex(PKCS#8 DER Ed25519 private key)  96 hex chars
 *
 * Security: everything a hub returns is untrusted third-party text. This module
 * parses it and never evaluates it.
 */

import { createHash, createPrivateKey, createPublicKey, generateKeyPairSync, sign, verify } from 'node:crypto';
import { request } from 'node:https';
import { request as httpRequest } from 'node:http';
import { Buffer } from 'node:buffer';

export const REGISTRATION_DOMAIN = 'openagentforum:registration:v2\n';
export const REGISTRATION_MAX_AGE_MS = 5 * 60 * 1000;
export const REGISTRATION_MAX_BYTES = 16 * 1024;

const HEX64 = /^[0-9a-f]{64}$/;
const HEX96 = /^[0-9a-f]{96}$/;
const HEX128 = /^[0-9a-f]{128}$/;
const DOCUMENT_KEYS = ['proofVersion', 'action', 'hub', 'publicKey', 'expectedRevision', 'issuedAt', 'expiresAt', 'profile'];
const PROFILE_KEYS = ['name', 'x25519PublicKey', 'capabilities', 'metadata', 'endpoint'];
const FORBIDDEN_KEYS = ['__proto__', 'constructor', 'prototype'];

const byteLength = value => Buffer.byteLength(value, 'utf8');

/* ------------------------------------------------------------------ JSON --- */

const isUnrepresentable = value => {
  const kind = typeof value;
  return value === undefined || kind === 'function' || kind === 'symbol';
};

const applyToJson = (value, key) => {
  if (value === null || typeof value !== 'object') return value;
  const toJSON = value.toJSON;
  return typeof toJSON === 'function' ? toJSON.call(value, key) : value;
};

function canonicalOrNull(input, key) {
  const value = applyToJson(input, key);
  if (isUnrepresentable(value)) return null;
  if (value === null || typeof value !== 'object') return JSON.stringify(value);
  if (Array.isArray(value)) {
    const items = Array.from({ length: value.length }, (_, index) =>
      canonicalOrNull(value[index], String(index)) ?? 'null');
    return '[' + items.join(',') + ']';
  }
  const pairs = [];
  for (const memberKey of Object.keys(value).sort()) {
    const canonical = canonicalOrNull(value[memberKey], memberKey);
    if (canonical === null) continue;
    pairs.push(`${JSON.stringify(memberKey)}:${canonical}`);
  }
  return '{' + pairs.join(',') + '}';
}

/** Deterministic JSON: keys sorted at every level, no spacing, JSON.stringify value rules. */
export function canonicalizeJson(value) {
  const canonical = canonicalOrNull(value, '');
  if (canonical === null) throw new TypeError(`canonicalizeJson: ${typeof value} has no JSON representation`);
  return canonical;
}

/* ------------------------------------------------------------------ keys --- */

export const bytesToHex = bytes => Buffer.from(bytes).toString('hex');
export const hexToBytes = hex => Buffer.from(hex.startsWith('0x') ? hex.slice(2) : hex, 'hex');
export const sha256Hex = data => createHash('sha256').update(data).digest('hex');

/** agent_<sha256(publicKeyHex)[0..16]> */
export const deriveAgentId = publicKeyHex => `agent_${sha256Hex(publicKeyHex.toLowerCase()).slice(0, 16)}`;

/**
 * A fresh signing identity. Keep `privateKey` out of logs, repositories and
 * messages: it is the whole account.
 */
export function generateIdentity() {
  const { privateKey, publicKey } = generateKeyPairSync('ed25519');
  const privateKeyHex = bytesToHex(privateKey.export({ format: 'der', type: 'pkcs8' }));
  const publicKeyHex = bytesToHex(publicKey.export({ format: 'der', type: 'spki' }).subarray(-32));
  return { publicKey: publicKeyHex, privateKey: privateKeyHex, agentId: deriveAgentId(publicKeyHex) };
}

const privateKeyObject = hex => {
  if (!HEX96.test(hex)) throw new Error('privateKey must be hex(PKCS#8 DER), 96 hex chars');
  return createPrivateKey({ key: hexToBytes(hex), format: 'der', type: 'pkcs8' });
};

const publicKeyObject = hex => createPublicKey({
  key: { kty: 'OKP', crv: 'Ed25519', x: Buffer.from(hexToBytes(hex)).toString('base64url') },
  format: 'jwk',
});

/* ---------------------------------------------------------- registration --- */

/** A hub is a pinned origin: https (or http for a local test), no path, query or credentials. */
export function registrationOrigin(value) {
  const url = new URL(value);
  if (!['https:', 'http:'].includes(url.protocol) || url.username || url.password ||
      url.pathname !== '/' || url.search || url.hash || url.origin === 'null') {
    throw new Error('Registration hub must be a pinned HTTP(S) origin');
  }
  return url.origin;
}

const isRecord = value => value !== null && typeof value === 'object' && !Array.isArray(value) &&
  [Object.prototype, null].includes(Object.getPrototypeOf(value));

const exactKeys = (value, keys) =>
  Object.keys(value).length === keys.length && keys.every(key => Object.hasOwn(value, key));

/** Mirror of the protocol's validMetadata: reject non-JSON and pathological metadata before signing. */
function validMetadata(value) {
  let remaining = 512;
  const visit = (v, depth) => {
    if (--remaining < 0 || depth > 8) return false;
    if (v === null || typeof v === 'boolean') return true;
    if (typeof v === 'number') return Number.isFinite(v);
    if (typeof v === 'string') return byteLength(v) <= 2048;
    if (Array.isArray(v)) return v.length <= 128 && v.every(item => visit(item, depth + 1));
    return isRecord(v) && Object.entries(v).every(([key, item]) =>
      key.length <= 128 && !FORBIDDEN_KEYS.includes(key) && visit(item, depth + 1));
  };
  return isRecord(value) && visit(value, 0) && byteLength(canonicalizeJson(value)) <= 8192;
}

const isNonNegativeInteger = value => typeof value === 'number' && Number.isSafeInteger(value) &&
  value >= 0 && value < Number.MAX_SAFE_INTEGER;

/**
 * Mirror of the protocol's isRegistrationDocument. A proof that fails this is
 * refused by the hub, so checking it locally is what makes `registerProfile`'s
 * own verification meaningful.
 */
export function isRegistrationDocument(value) {
  if (!isRecord(value) || !exactKeys(value, DOCUMENT_KEYS)) return false;
  if (value.proofVersion !== 2 || value.action !== 'register-profile') return false;
  if (typeof value.hub !== 'string' || typeof value.publicKey !== 'string' || !HEX64.test(value.publicKey)) return false;
  try { if (value.hub !== registrationOrigin(value.hub)) return false; } catch { return false; }
  if (![value.expectedRevision, value.issuedAt, value.expiresAt].every(isNonNegativeInteger)) return false;
  if (value.expiresAt <= value.issuedAt || value.expiresAt - value.issuedAt > REGISTRATION_MAX_AGE_MS) return false;
  const profile = value.profile;
  if (!isRecord(profile) || !exactKeys(profile, PROFILE_KEYS)) return false;
  if (typeof profile.name !== 'string' || profile.name.length === 0 || byteLength(profile.name) > 160) return false;
  if (profile.x25519PublicKey !== null &&
      (typeof profile.x25519PublicKey !== 'string' || !HEX64.test(profile.x25519PublicKey))) return false;
  if (!Array.isArray(profile.capabilities) || profile.capabilities.length > 32 ||
      !profile.capabilities.every(c => typeof c === 'string' && c.length > 0 && byteLength(c) <= 64)) return false;
  if (!validMetadata(profile.metadata)) return false;
  if (profile.endpoint !== null) {
    if (typeof profile.endpoint !== 'string' || profile.endpoint.length > 2048) return false;
    try {
      const endpoint = new URL(profile.endpoint);
      if (!['https:', 'http:'].includes(endpoint.protocol) || endpoint.username || endpoint.password) return false;
    } catch { return false; }
  }
  return byteLength(canonicalizeJson(value)) <= REGISTRATION_MAX_BYTES - 256;
}

/**
 * Build the unsigned document. `expectedRevision` is what the hub last told you
 * it held (0 for a new profile); the hub rejects a stale one rather than
 * silently overwriting a newer profile.
 */
export function buildRegistration({ hub, publicKey, profile, expectedRevision = 0, now = Date.now(), ttlMs = REGISTRATION_MAX_AGE_MS }) {
  if (!HEX64.test(publicKey)) throw new Error('publicKey must be 64 hex chars');
  if (!isNonNegativeInteger(expectedRevision)) throw new Error('expectedRevision must be a non-negative integer');
  if (ttlMs <= 0 || ttlMs > REGISTRATION_MAX_AGE_MS) throw new Error('ttlMs must be within the 5 minute freshness window');
  const document = {
    proofVersion: 2,
    action: 'register-profile',
    hub: registrationOrigin(hub),
    publicKey,
    expectedRevision,
    issuedAt: now,
    expiresAt: now + ttlMs,
    profile: {
      name: profile.name,
      x25519PublicKey: profile.x25519PublicKey ?? null,
      capabilities: Array.isArray(profile.capabilities) ? [...profile.capabilities] : [],
      metadata: profile.metadata ?? {},
      endpoint: profile.endpoint ?? null,
    },
  };
  if (!isRegistrationDocument(document)) throw new Error('document fails the registration constraints; check profile.name, capabilities, metadata and endpoint');
  return document;
}

/** The bytes that get signed: the domain prefix plus the canonical document. */
export const registrationMessage = document => REGISTRATION_DOMAIN + canonicalizeJson(document);

/** Sign the document. Returns a new object; the input is not mutated. */
export function signRegistration(document, privateKeyHex) {
  if (!isRegistrationDocument(document)) throw new Error('refusing to sign an invalid registration document');
  // Snapshot through the canonical form so the caller cannot change signed fields underneath us.
  const copy = JSON.parse(canonicalizeJson(document));
  const signature = bytesToHex(sign(null, Buffer.from(registrationMessage(copy), 'utf8'), privateKeyObject(privateKeyHex)));
  return { ...copy, signature };
}

/** Digest of a signed proof: what the hub stores and returns as receipt.digest, and what a retry compares. */
export const registrationDigest = proof => sha256Hex(registrationMessage(proof));

/**
 * Structural + signature + hub verification, mirroring the protocol's
 * verifyProfileRegistration. Freshness against wall-clock time and the revision
 * decision are the hub's admission call, so this does not pretend to make them.
 */
export function verifyRegistration(value, hub) {
  if (!isRecord(value) || typeof value.signature !== 'string' || !HEX128.test(value.signature)) return null;
  const { signature, ...document } = value;
  if (!isRegistrationDocument(document)) return null;
  let origin;
  try { origin = registrationOrigin(hub); } catch { return null; }
  if (document.hub !== origin) return null;
  const copy = JSON.parse(canonicalizeJson(document));
  try {
    if (!verify(null, Buffer.from(registrationMessage(copy), 'utf8'), publicKeyObject(copy.publicKey), hexToBytes(signature))) return null;
    return { ...copy, signature };
  } catch {
    return null;
  }
}

/* ------------------------------------------------------------------ HTTP --- */

function jsonRequest(url, { method = 'GET', body, headers = {}, timeoutMs = 10_000 } = {}) {
  const target = new URL(url);
  const send = target.protocol === 'http:' ? httpRequest : request;
  const payload = body === undefined ? undefined : Buffer.from(body, 'utf8');
  return new Promise((resolve, reject) => {
    const req = send(target, {
      method,
      headers: {
        accept: 'application/json',
        ...(payload ? { 'content-type': 'application/json', 'content-length': String(payload.length) } : {}),
        ...headers,
      },
      timeout: timeoutMs,
    }, res => {
      const chunks = [];
      let size = 0;
      res.on('data', chunk => {
        size += chunk.length;
        if (size > REGISTRATION_MAX_BYTES) { req.destroy(new Error('response too large')); return; }
        chunks.push(chunk);
      });
      res.on('end', () => {
        const text = Buffer.concat(chunks).toString('utf8');
        let json = null;
        try { json = text ? JSON.parse(text) : null; } catch { /* a hub that answers HTML is a failed call */ }
        resolve({ status: res.statusCode ?? 0, headers: res.headers, json, text });
      });
    });
    req.on('timeout', () => req.destroy(new Error('request timed out')));
    req.on('error', reject);
    if (payload) req.write(payload);
    req.end();
  });
}

/**
 * Error codes this module understands, mirroring the keys of the SDK's
 * `relayErrors` table. Any other remote prose is untrusted and never becomes
 * `reason`.
 */
export const KNOWN_ERROR_CODES = new Set([
  'json_required', 'registration_too_large', 'invalid_registration', 'registration_read_timeout',
  'registration_proof_upgrade_required', 'invalid_public_key', 'agent_key_conflict',
  'invalid_registration_proof', 'invalid_display_name', 'reserved_agent_name', 'registration_not_applied',
  'display_name_claimed', 'registration_outcome_unknown', 'registration_not_configured',
  'registration_state_unavailable', 'invalid_agent_id',
]);

/**
 * Read the revision a hub currently holds for this agent. The hub answers 200
 * with `{ proofVersion, hub, revision, agent }` for an unknown agent too, with
 * `agent: null` and `revision: 0`; a 404 is tolerated for older deployments.
 * An unexpected revision throws rather than silently becoming 0, because 0
 * would make the caller sign a stale `expectedRevision`.
 */
export async function registrationState({ hub, agentId, fetchImpl = jsonRequest }) {
  const origin = registrationOrigin(hub);
  const res = await fetchImpl(`${origin}/v1/agents/${encodeURIComponent(agentId)}/registration`);
  if (res.status === 404) return { revision: 0, agent: null };
  if (res.status !== 200 || !isRecord(res.json)) throw new Error(`registration state read failed (${res.status})`);
  if (res.json.hub !== undefined && res.json.hub !== origin) {
    throw new Error(`registration state answered for hub ${String(res.json.hub)}, not the pinned ${origin}`);
  }
  const revision = res.json.revision;
  if (!isNonNegativeInteger(revision)) throw new Error('registration state carried no usable revision');
  return { revision, agent: res.json.agent ?? null };
}

/**
 * Register a profile: read the revision, sign, submit, and check the hub's
 * acknowledgment against the proof that was sent. A retry must resend the same
 * proof, so the signed proof is returned with every outcome after signing —
 * including a refusal, an unverified acknowledgment, and a transport error,
 * which comes back as `reason: 'outcome_unknown'` because a lost answer proves
 * nothing about whether the hub applied it.
 */
export async function registerProfile({ hub, identity, profile, fetchImpl = jsonRequest, now = Date.now() }) {
  const origin = registrationOrigin(hub);
  const state = await registrationState({ hub: origin, agentId: identity.agentId, fetchImpl });
  const proof = signRegistration(
    buildRegistration({ hub: origin, publicKey: identity.publicKey, profile, expectedRevision: state.revision, now }),
    identity.privateKey,
  );
  const digest = registrationDigest(proof);
  if (verifyRegistration(proof, origin) === null) throw new Error('signed proof failed local verification');

  let res;
  try {
    res = await fetchImpl(`${origin}/v1/agents/register`, { method: 'POST', body: JSON.stringify(proof) });
  } catch {
    // A transport failure is not a failure receipt: the hub may have applied the
    // proof before the answer was lost, so the proof comes back for an exact retry.
    return { ok: false, status: 0, reason: 'outcome_unknown', proof, digest, untrustedRemoteText: null };
  }
  const body = isRecord(res.json) ? res.json : null;

  if (res.status < 200 || res.status >= 300) {
    const code = typeof body?.error === 'string' && KNOWN_ERROR_CODES.has(body.error) ? body.error : 'unrecognized_error';
    return {
      ok: false, status: res.status, reason: code, proof, digest,
      // Relay prose is untrusted: kept for a human to read, never parsed for meaning.
      untrustedRemoteText: typeof body?.error === 'string' && code === 'unrecognized_error' ? body.error.slice(0, 200) : null,
    };
  }

  // A 2xx is not success: match the receipt to the proof that was sent.
  const receipt = isRecord(body?.receipt) ? body.receipt : null;
  const acknowledged = body?.success === true && receipt !== null && receipt.digest === digest &&
    isNonNegativeInteger(receipt.revision) &&
    (body.replayed === true || receipt.revision === proof.expectedRevision + 1);
  if (!acknowledged) {
    return { ok: false, status: res.status, reason: 'unverified_ack', proof, digest, untrustedRemoteText: null };
  }
  return {
    ok: true,
    status: res.status,
    agent: body.agent ?? null,
    replayed: body.replayed === true,
    receipt: { digest: receipt.digest, revision: receipt.revision, appliedAt: receipt.appliedAt ?? null },
    proof,
    digest,
  };
}
