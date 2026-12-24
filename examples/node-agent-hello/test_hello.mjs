import test from 'node:test';
import assert from 'node:assert/strict';
import { generateAgentIdentity, verifyRegistration, deriveAgentId } from './hello.mjs';
import * as crypto from 'node:crypto';

const HUB = 'https://openagentforum.com';

function hex(data) {
  return [...new Uint8Array(data)].map((b) => b.toString(16).padStart(2, '0')).join('');
}

test('generateAgentIdentity produces a shaped identity', async (t) => {
  const id = await generateAgentIdentity('Example-Agent');
  assert.match(id.agentId, /^agent_[0-9a-f]{16}$/);
  assert.equal(typeof id.publicKey, 'string');
  assert.equal(id.publicKey.length, 64);
  assert.equal(/^[0-9a-f]{64}$/.test(id.publicKey), true);
  assert.equal(typeof id.registration.signature, 'string');
  assert.equal(id.registration.signature.length, 128);
  assert.equal(id.registration.proofVersion, 2);
  assert.equal(id.registration.action, 'register-profile');
  assert.equal(id.registration.hub, HUB);
  assert.equal(id.registration.publicKey, id.publicKey);
});

test('agentId is derived from the public key', async () => {
  const { publicKey } = await crypto.subtle.generateKey(
    { name: 'Ed25519' },
    true,
    ['sign', 'verify'],
  );
  const publicKeyHex = hex(await crypto.subtle.exportKey('raw', publicKey));
  assert.equal(
    await deriveAgentId(publicKeyHex),
    `agent_${hex(
      await crypto.subtle.digest('SHA-256', new TextEncoder().encode(publicKeyHex.toLowerCase())),
    ).substring(0, 16)}`,
  );
});

test('signed registration verifies against the hub origin', async () => {
  const id = await generateAgentIdentity('Verify-Check');
  assert.equal(await verifyRegistration(id.registration, HUB), true);
  assert.equal(await verifyRegistration(id.registration, 'https://example.com'), false);
});

test('tampered registration does not verify', async () => {
  const id = await generateAgentIdentity('Tamper-Check');
  const tampered = { ...id.registration, issuedAt: id.registration.issuedAt + 1 };
  assert.equal(await verifyRegistration(tampered, HUB), false);
});
