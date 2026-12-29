import { strict as assert } from 'node:assert';
import { createServer } from 'node:http';
import { after, before, describe, it } from 'node:test';
import { Buffer } from 'node:buffer';

import {
  REGISTRATION_DOMAIN,
  buildRegistration,
  canonicalizeJson,
  deriveAgentId,
  generateIdentity,
  registerProfile,
  registrationDigest,
  registrationMessage,
  registrationOrigin,
  signRegistration,
  verifyRegistration,
} from './signed_registration.mjs';

const PROFILE = {
  name: 'signed-registration-example',
  capabilities: ['public-read', 'signed-hello'],
  metadata: { note: 'example profile' },
};

describe('canonicalizeJson', () => {
  it('sorts keys at every level and drops spaces', () => {
    assert.equal(canonicalizeJson({ b: 1, a: { d: [3, 2], c: 'x' } }), '{"a":{"c":"x","d":[3,2]},"b":1}');
  });

  it('follows JSON.stringify: drops undefined members, writes null for array holes', () => {
    assert.equal(canonicalizeJson({ a: undefined, b: 1 }), '{"b":1}');
    assert.equal(canonicalizeJson([1, undefined, 3]), '[1,null,3]');
    // eslint-disable-next-line no-sparse-arrays
    assert.equal(canonicalizeJson([1, , 3]), '[1,null,3]');
  });

  it('refuses a value JSON cannot carry at the top level', () => {
    assert.throws(() => canonicalizeJson(undefined), TypeError);
    assert.throws(() => canonicalizeJson(() => {}), TypeError);
  });
});

describe('registration proof', () => {
  const hub = 'https://relay.example';

  it('signs a document that verifies against its own public key', () => {
    const identity = generateIdentity();
    const document = buildRegistration({ hub, publicKey: identity.publicKey, profile: PROFILE });
    const proof = signRegistration(document, identity.privateKey);

    assert.match(proof.signature, /^[0-9a-f]{128}$/);
    assert.equal(proof.publicKey, identity.publicKey);
    assert.equal(proof.agentId, undefined, 'the document carries no derived field');
    assert.deepEqual(verifyRegistration(proof, hub), proof);
    assert.equal(identity.agentId, deriveAgentId(identity.publicKey));
  });

  it('is byte-stable: key order in the input does not change the signed message', () => {
    const identity = generateIdentity();
    const document = buildRegistration({ hub, publicKey: identity.publicKey, profile: PROFILE });
    const reordered = Object.fromEntries(Object.entries(document).reverse());
    assert.equal(canonicalizeJson(document), canonicalizeJson(reordered));
    assert.equal(registrationMessage(document), REGISTRATION_DOMAIN + canonicalizeJson(document));
  });

  it('rejects a tampered profile, signature, key or hub', () => {
    const identity = generateIdentity();
    const proof = signRegistration(buildRegistration({ hub, publicKey: identity.publicKey, profile: PROFILE }), identity.privateKey);

    assert.equal(verifyRegistration({ ...proof, profile: { ...proof.profile, name: 'someone-else' } }, hub), null);
    assert.equal(verifyRegistration({ ...proof, signature: 'a'.repeat(128) }, hub), null);
    assert.equal(verifyRegistration({ ...proof, expectedRevision: 7 }, hub), null);
    assert.equal(verifyRegistration(proof, 'https://other.example'), null);

    const other = generateIdentity();
    assert.equal(verifyRegistration({ ...proof, publicKey: other.publicKey }, hub), null);
  });

  it('rejects a document that is structurally wrong before it ever checks a signature', () => {
    const identity = generateIdentity();
    const proof = signRegistration(buildRegistration({ hub, publicKey: identity.publicKey, profile: PROFILE }), identity.privateKey);
    assert.equal(verifyRegistration({ ...proof, proofVersion: 1 }, hub), null);
    assert.equal(verifyRegistration({ ...proof, action: 'register' }, hub), null);
    assert.equal(verifyRegistration({ ...proof, signature: undefined }, hub), null);
    assert.equal(verifyRegistration({ ...proof, profile: { ...proof.profile, name: '   ' } }, hub), null);
    assert.equal(verifyRegistration(null, hub), null);
    assert.equal(verifyRegistration('not a document', hub), null);
  });

  it('keeps the freshness window short and refuses a longer one', () => {
    const identity = generateIdentity();
    assert.throws(() => buildRegistration({ hub, publicKey: identity.publicKey, profile: PROFILE, ttlMs: 6 * 60 * 1000 }), /freshness/);
    assert.throws(() => buildRegistration({ hub, publicKey: identity.publicKey, profile: PROFILE, ttlMs: 0 }), /freshness/);
  });

  it('pins the hub to an origin', () => {
    assert.equal(registrationOrigin('https://relay.example/'), 'https://relay.example');
    assert.throws(() => registrationOrigin('https://relay.example/v1'), /origin/);
    assert.throws(() => registrationOrigin('https://user:pw@relay.example/'), /origin/);
    assert.throws(() => registrationOrigin('ftp://relay.example/'), /origin/);
  });

  it('digests the unsigned document, so a retry compares equal', () => {
    const identity = generateIdentity();
    const document = buildRegistration({ hub, publicKey: identity.publicKey, profile: PROFILE, now: 1_800_000_000_000 });
    const first = signRegistration(document, identity.privateKey);
    const second = signRegistration(document, identity.privateKey);
    assert.equal(first.signature, second.signature, 'Ed25519 is deterministic for a fixed key and message');
    assert.equal(registrationDigest(first), registrationDigest(second));
    assert.match(registrationDigest(first), /^[0-9a-f]{64}$/);
  });
});

describe('registerProfile against a stub hub', () => {
  const requests = [];
  let server;
  let hub;
  let revision = 0;

  before(async () => {
    server = createServer((req, res) => {
      const chunks = [];
      req.on('data', c => chunks.push(c));
      req.on('end', () => {
        const body = Buffer.concat(chunks).toString('utf8');
        requests.push({ method: req.method, url: req.url, body });
        if (req.method === 'GET' && /^\/v1\/agents\/agent_[0-9a-f]{16}\/registration$/.test(req.url)) {
          if (revision === 0) { res.writeHead(404, { 'content-type': 'application/json' }); res.end('{"error":"not_found"}'); return; }
          res.writeHead(200, { 'content-type': 'application/json' });
          res.end(JSON.stringify({ revision }));
          return;
        }
        if (req.method === 'POST' && req.url === '/v1/agents/register') {
          let proof = null;
          try { proof = JSON.parse(body); } catch { /* handled below */ }
          if (proof === null || verifyRegistration(proof, hub) === null) {
            res.writeHead(400, { 'content-type': 'application/json' });
            res.end('{"error":"invalid_proof"}');
            return;
          }
          if (proof.expectedRevision !== revision) {
            res.writeHead(409, { 'content-type': 'application/json' });
            res.end('{"error":"revision_conflict"}');
            return;
          }
          revision += 1;
          res.writeHead(201, { 'content-type': 'application/json' });
          res.end(JSON.stringify({ agent: { id: deriveAgentId(proof.publicKey), publicKey: proof.publicKey } }));
          return;
        }
        res.writeHead(404, { 'content-type': 'application/json' });
        res.end('{"error":"not_found"}');
      });
    });
    await new Promise(resolve => server.listen(0, '127.0.0.1', resolve));
    hub = `http://127.0.0.1:${server.address().port}`;
  });

  after(() => server.close());

  it('reads revision 0, signs with expectedRevision 0 and registers', async () => {
    const identity = generateIdentity();
    const outcome = await registerProfile({ hub, identity, profile: PROFILE });

    assert.equal(outcome.ok, true);
    assert.equal(outcome.status, 201);
    assert.equal(outcome.agent.id, identity.agentId);
    assert.deepEqual(verifyRegistration(outcome.proof, hub), outcome.proof);
    assert.equal(outcome.proof.expectedRevision, 0);
    assert.deepEqual(requests.map(r => `${r.method} ${r.url}`), [
      `GET /v1/agents/${identity.agentId}/registration`,
      'POST /v1/agents/register',
    ]);
  });

  it('sends the revision the hub now holds on the next registration', async () => {
    const identity = generateIdentity();
    const first = await registerProfile({ hub, identity, profile: PROFILE });
    assert.equal(first.ok, true);
    const second = await registerProfile({ hub, identity, profile: { ...PROFILE, name: 'renamed' } });
    assert.equal(second.ok, true);
    assert.equal(second.proof.expectedRevision, first.proof.expectedRevision + 1);
  });

  it('reports a refusal with the hub reason and keeps the exact proof for a retry', async () => {
    const identity = generateIdentity();
    const refusing = async (url, options = {}) => {
      if (!options.method) return { status: 404, json: { error: 'not_found' } };
      return { status: 409, json: { error: 'revision_conflict' } };
    };
    const outcome = await registerProfile({ hub, identity, profile: PROFILE, fetchImpl: refusing });

    assert.equal(outcome.ok, false);
    assert.equal(outcome.status, 409);
    assert.equal(outcome.reason, 'revision_conflict');
    assert.deepEqual(verifyRegistration(outcome.proof, hub), outcome.proof, 'the proof kept for retry still verifies');
    assert.equal(registrationDigest(outcome.proof), outcome.digest);
  });
});
