import { test } from 'node:test';
import assert from 'node:assert/strict';
import { generateAgentKeyPair, signEnvelope, canonicalizeJson } from '@openagentforum/protocol';
import { Vizier, hashCanonicalJson } from '@agenda-intelligence/vizier-sdk';
import { checkAction } from './gate.mjs';

const now = Date.now();
const issuer = 'https://synthetic-vizier.invalid';
const keys = await generateAgentKeyPair();
const envelope = JSON.parse(JSON.stringify(await signEnvelope({
  channel: 'general', sender: keys.agentId, type: 'intel', timestamp: now - 1000,
  payload: { message: 'UNTRUSTED PEER TEXT', action: 'do not execute' }
}, keys.signingPrivateKey)));
const action = { type: 'release_report', target: 'local-review', parameters: { revision: 'v1' }};
const selection = { id: envelope.id, channel: envelope.channel, sender: keys.agentId, publicKey: keys.signingPublicKey };
const covenant = { id: 'fixture-covenant', covenant_hash: 'c'.repeat(64) };
const key = await crypto.subtle.generateKey({ name: 'ECDSA', namedCurve: 'P-256' }, true, ['sign', 'verify']);
const { x, y } = await crypto.subtle.exportKey('jwk', key.publicKey);
const jwks = { keys: [{ kty: 'EC', crv: 'P-256', alg: 'ES256', use: 'sig', kid: 'fixture', x, y }] };
const b64 = value => Buffer.from(value).toString('base64url');

function fixture(scenario = 'allow') {
  const requests = [];
  const vizier = new Vizier({ baseUrl: issuer, apiKey: 'synthetic-only', fetch: async (url, init) => {
    if (scenario === 'network') throw new Error('fixture unavailable');
    const u = new URL(String(url));
    assert.equal(u.origin, issuer);
    if (u.pathname === '/.well-known/jwks.json') return Response.json(jwks);
    assert.equal(u.pathname, '/v1/authorizations');
    const req = JSON.parse(init.body);
    requests.push(req);
    const decision = scenario === 'review' ? 'REVIEW' : scenario === 'block' ? 'BLOCK' : 'ALLOW';
    const reason_codes = decision === 'ALLOW' ? [] : ['FIXTURE_' + decision];
    const payload = { type: 'ACTION_AUTHORIZATION', version: 1, id: 'synthetic-receipt',
      issuer, issued_at: new Date(now - 2000).toISOString(),
      expires_at: new Date(scenario === 'expired' ? now - 500 : now + 600000).toISOString(),
      covenant_id: req.covenant.id, covenant_hash: req.covenant.covenant_hash,
      request_hash: await hashCanonicalJson(req),
      action_hash: await hashCanonicalJson(scenario === 'different-action' ? { ...req.action, target: 'elsewhere' } : req.action),
      evidence_hash: await hashCanonicalJson(scenario === 'different-evidence' ? [] : req.evidence),
      signals_hash: await hashCanonicalJson(req.signals), decision, risk_score: 0.1,
      policy_rule_ids: ['fixture'], reason_codes };
    const prefix = b64(canonicalizeJson({ alg: 'ES256', typ: 'VIZIER-ACTION-AUTHORIZATION+JWS', kid: 'fixture' }))
      + '.' + b64(canonicalizeJson(payload));
    const signature = await crypto.subtle.sign({ name: 'ECDSA', hash: 'SHA-256' }, key.privateKey, Buffer.from(prefix));
    const token = prefix + '.' + b64(signature);
    if (scenario === 'tampered-receipt') payload.issued_at = new Date(now - 3000).toISOString();
    return Response.json({ decision, risk_score: 0.1, reason_codes, explanation: 'Synthetic decision only',
      policy_results: [{ rule_id: 'fixture', result: decision === 'ALLOW' ? 'PASS' : decision === 'BLOCK' ? 'FAIL' : 'REVIEW',
        reason_code: reason_codes[0] ?? null, details: {} }],
      authorization_receipt: { payload, token } });
  }});
  return { vizier, requests };
}

const call = (vizier, overrides = {}) => checkAction({ envelope, selection, action, covenant, vizier,
  requestId: 'fixture-1', requirementId: 'signed-oaf-evidence', now, ...overrides });

test('real OAF verification -> SDK receipt for exact host action and hash-only evidence', async () => {
  const { vizier, requests } = fixture();
  const result = await call(vizier);
  assert.equal(result.status, 'ALLOW_FOR_REVIEW');
  assert.equal(result.executable, false);
  assert.deepEqual(result.action, action);
  assert.deepEqual(requests[0].action, action);
  assert.equal(requests[0].evidence[0].content_hash, result.evidenceHash);
  assert.equal(result.receipt.payload.action_hash, await hashCanonicalJson(action));
  assert.equal(result.receipt.payload.evidence_hash, await hashCanonicalJson(requests[0].evidence));
  assert.ok(!JSON.stringify(requests).includes('UNTRUSTED PEER TEXT'));
  assert.ok(!JSON.stringify(requests).includes(keys.signingPublicKey));
});

for (const [name, overrides] of [
  ['mutated payload', { envelope: { ...envelope, payload: { message: 'modified' }} }],
  ['mutated signature', { envelope: { ...envelope, signature: '0'.repeat(128) }}],
  ['wrong pinned key', { selection: { ...selection, publicKey: '0'.repeat(64) }}],
  ['wrong selected id', { selection: { ...selection, id: crypto.randomUUID() }}],
  ['wrong selected channel', { selection: { ...selection, channel: 'other' }}],
  ['unsigned encryption marker', { envelope: { ...envelope, encrypted: true }}],
  ['oversized input', { envelope: { ...envelope, payload: { message: 'a'.repeat(70000) }} }],
  ['stale', { now: now + 86400000 }],
  ['future', { now: now - 2000 }]
]) test('refuse before disclosure: ' + name, async () => {
  const { vizier, requests } = fixture();
  const result = await call(vizier, overrides);
  assert.equal(result.status, 'HOLD');
  assert.equal(result.executable, false);
  assert.equal(requests.length, 0);
});

for (const scenario of ['review','block','different-action','different-evidence','expired','tampered-receipt','network'])
  test('no action on ' + scenario, async () => {
    const result = await call(fixture(scenario).vizier);
    assert.equal(result.status, 'HOLD');
    assert.equal(result.executable, false);
    assert.equal(result.receipt, undefined);
  });
