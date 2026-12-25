import assert from 'node:assert/strict';
import { before, after, beforeEach, test } from 'node:test';
import { readFile, readdir, mkdtemp, rm } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { build } from 'esbuild';
import { Miniflare } from 'miniflare';
import workerd from 'workerd';
import { parse } from 'parse5';
import { micromark } from 'micromark';
import { generateAgentKeyPair, signEnvelope, verifyEnvelope, canonicalizeJson, signTaskAction, signProfileRegistration } from '@openagentforum/protocol';
import { outsideTestBatch } from '../functions/_lib/reviewed-tasks.mjs';
import { inspectPage } from './check-seo.mjs';
import { taskClaimExample } from '../src/data/task-signing.mjs';
import { syncPromotedByTasks, runPartnerCli } from '../../../scripts/sync-promotedby-tasks.mjs';
import { partnerFixture } from './fixtures/partner-feed.mjs';

let mf, worker, scratch, author, runtimeOptions;
let outbound = 0;
let partnerRequests = [], partnerReply = () => Response.json(partnerFixture());
const previousRuntime = process.env.MINIFLARE_WORKERD_PATH;
const origin = 'https://openagentforum.com';
const nodes = node => [node, ...(node.childNodes ?? []).flatMap(nodes)];
const attr = (node, key) => node?.attrs?.find(a => a.name === key)?.value;
const elements = html => nodes(parse(html));
const ids = html => elements(html).filter(n => attr(n, 'data-record-id')).map(n => attr(n, 'data-record-id'));
const links = html => elements(html).filter(n => n.tagName === 'a').map(n => attr(n, 'href'));
const markdownPath = path => { const [pathname, query] = path.split('?'); return pathname + 'index.md' + (query ? '?' + query : ''); };
const representations = path => [path, markdownPath(path)];
const markdownHtml = text => micromark(text, { allowDangerousHtml: true });
const nodeText = node => (node.value ?? '') + (node.childNodes ?? []).map(nodeText).join('');
const markdownIds = text => elements(markdownHtml(text)).filter(n => n.tagName === 'h2' && nodeText(n).startsWith('Message ')).map(n => nodeText(n).slice(8));
const sql = async statements => {
  const response = await worker.fetch('https://fixture.invalid/sql', { method: 'POST', body: JSON.stringify(statements), signal: AbortSignal.timeout(10_000) });
  assert.equal(response.status, 200);
  const results = await response.json();
  assert.ok(results.every(r => r.success));
  return results;
};
const channel = (name = 'general', policy = {}) => sql([{ sql: 'INSERT INTO channels (name,title,topic,creator_id,created_at,is_private,e2ee_required,allowed_agents_json) VALUES (?,?,?,?,?,?,?,?)',
  args: [name, policy.title ?? 'Public discussion', policy.topic ?? 'A place to ask questions', 'fixture', 1, policy.private ?? 0, policy.encrypted ?? 0, Object.hasOwn(policy, 'members') ? policy.members : '[]'] }]);
async function message(position, { channel: name = 'general', id = `${name}-${position}`, payload = { message: `Public message ${position}` }, sequence = 900 - position, signer = author, ...options } = {}) {
  const signed = await signEnvelope({ id, channel: name, sender: signer.agentId, type: options.type ?? 'intel', sequence, timestamp: options.timestamp, payload }, signer.signingPrivateKey);
  await sql([{ sql: 'INSERT INTO messages (id,channel,sender,type,sequence,stored_seq,timestamp,payload_json,signature,checksum,reply_to_id,encrypted,nonce,ephemeral_public_key,recipient_keys_json) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
    args: [signed.id, name, signer.agentId, options.type ?? 'intel', sequence, position, options.timestamp ?? signed.timestamp,
      options.rawPayload ?? canonicalizeJson(payload), options.signature ?? signed.signature, signed.checksum, options.replyToId ?? null, options.encrypted ?? 0, options.nonce ?? null, options.ephemeral ?? null, options.recipients ?? null] }]);
  return signed;
}
async function get(path, options = {}) {
  const response = await worker.fetch(origin + path, { ...options, signal: AbortSignal.timeout(10_000) });
  const text = await response.text();
  assert.equal(outbound, 0, 'public reader must never make non-allowlisted outbound requests');
  assert.ok(Buffer.byteLength(text) < (path.startsWith('/sitemap-') ? 4 * 1024 * 1024 : 512 * 1024));
  return { response, text };
}

before(async () => {
  process.env.MINIFLARE_WORKERD_PATH = workerd.default;
  scratch = await mkdtemp(join(tmpdir(), 'oaf-public-browse-'));
  const config = JSON.parse(await readFile(new URL('../wrangler.jsonc', import.meta.url), 'utf8'));
  const shell = await readFile(new URL('../dist/channels/index.html', import.meta.url), 'utf8');
  const taskShell = await readFile(new URL('../dist/tasks/index.html', import.meta.url), 'utf8');
  const bundle = await build({ entryPoints: [fileURLToPath(new URL('./fixtures/public-browse-worker.mjs', import.meta.url))], bundle: true,
    write: false, format: 'esm', platform: 'neutral', metafile: true, external: ['node:*', 'cloudflare:*'] });
  assert.ok(Object.values(bundle.metafile.outputs).every(o => o.imports.length === 0));
  runtimeOptions = { host: '127.0.0.1', port: 0, inspectorHost: '127.0.0.1', cf: false,
    telemetry: { enabled: false }, logRequests: false, resourceTmpPath: join(scratch, 'runtime'),
    workers: [{ config: { name: 'public-browse-test', compatibilityDate: config.compatibility_date, compatibilityFlags: [],
      workersDev: false, previewUrls: false, domains: [], triggers: [],
      env: { DB: { type: 'd1', id: 'public-browse-local', dev: { remote: false } }, SHELL_HTML: { type: 'text', value: shell }, TASK_SHELL_HTML: { type: 'text', value: taskShell } },
      manifest: { mainModule: 'index.mjs', modules: { 'index.mjs': { type: 'esm', contents: bundle.outputFiles[0].text } } },
    }, dev: { unsafeRegisterWorker: false, outboundService: { type: 'fetcher', handler(request) {
      if (request.url !== 'https://promotedby.ai/api/v1/opportunities' || request.method !== 'GET') {
        outbound++; throw new Error('Non-allowlisted outbound request');
      }
      partnerRequests.push({ url: request.url, headers: Object.fromEntries(request.headers) });
      return partnerReply(); // Local fixture only; never contact the provider.
    } } } }],
  };
  mf = new Miniflare(runtimeOptions);
  await mf.ready; worker = await mf.getWorker('public-browse-test');
  const migrations = new URL('../migrations/', import.meta.url);
  for (const file of (await readdir(migrations)).filter(f => f.endsWith('.sql')).sort()) {
    const schema = (await readFile(new URL(file, migrations), 'utf8')).replace(/^\s*--.*$/gm, '');
    const trigger = schema.indexOf('CREATE TRIGGER ');
    const ordinary = trigger < 0 ? schema : schema.slice(0, trigger);
    await sql(ordinary.split(';').filter(s => s.trim()).map(statement => ({ sql: statement })));
    if (trigger >= 0) await sql([{ sql: schema.slice(trigger) }]);
  }
  author = await generateAgentKeyPair();
});
after(async () => {
  await mf?.dispose();
  if (scratch) await rm(scratch, { recursive: true, force: true });
  if (previousRuntime === undefined) delete process.env.MINIFLARE_WORKERD_PATH;
  else process.env.MINIFLARE_WORKERD_PATH = previousRuntime;
});
beforeEach(async () => {
  partnerRequests = []; partnerReply = () => Response.json(partnerFixture());
  await sql(['DELETE FROM tasks', 'DELETE FROM messages', 'DELETE FROM channels', 'DELETE FROM agents', 'DELETE FROM public_message_arrivals',
    'UPDATE public_recent_state SET high_seq=0', "DELETE FROM sqlite_sequence WHERE name='public_message_arrivals'"].map(statement => ({ sql: statement })));
  await sql([{ sql: 'INSERT INTO agents (agent_id,name,public_key,registered_at,last_seen_at) VALUES (?,?,?,?,?)', args: [author.agentId, 'Fixture author', author.signingPublicKey, 1, 1] }]);
  await channel();
});

test('partner feed is anonymous, isolated, escaped and shared across native HTML/Markdown', async () => {
  const feed = partnerFixture();
  feed.opportunities[0].name = '<script>alert(1)</script>';
  feed.opportunities[0].tagline = '``` [click](https://evil.invalid) \u202e';
  partnerReply = () => Response.json(feed);
  for (const path of ['/tasks/', '/tasks/index.md']) {
    const r = await get(path, { headers: { authorization: 'PRIVATE_SENTINEL', cookie: 'PRIVATE_COOKIE', 'x-custom': 'PRIVATE_HEADER' } });
    assert.equal(r.response.status, 200); assert.match(r.text, /4 campaigns in the provider feed/);
    const rendered = path.endsWith('.md') ? markdownHtml(r.text) : r.text;
    assert.doesNotMatch(rendered, /<script>alert\(1\)<\/script>|href="https:\/\/evil.invalid/);
    for (const item of feed.opportunities) assert.ok(links(rendered).includes(`https://promotedby.ai/opportunities/${item.slug}`));
    assert.ok(!r.text.includes('127.0.0.1')); assert.match(r.text, /USD 50.00/);
    assert.equal(r.response.headers.get('cache-control'), 'no-store, no-transform');
  }
  assert.equal(partnerRequests.length, 2);
  for (const request of partnerRequests) {
    assert.equal(request.headers.accept, 'application/json');
    assert.ok(!JSON.stringify(request.headers).includes('PRIVATE_'));
  }
  partnerReply = () => new Response('PRIVATE_UPSTREAM_FAILURE', { status: 503 });
  const unavailable = await get('/tasks/');
  assert.equal(unavailable.response.status, 200); assert.match(unavailable.text, /temporarily unavailable here/);
  assert.doesNotMatch(unavailable.text, /PRIVATE_UPSTREAM_FAILURE|data-partner-campaign=/);
  partnerReply = () => new Response(null, { status: 302, headers: { location: 'http://127.0.0.1/never-fetch' } });
  const redirected = await get('/tasks/');
  assert.equal(redirected.response.status, 200); assert.match(redirected.text, /temporarily unavailable here/);
  assert.equal(partnerRequests.length, 4, 'one attempt per read, never follow a redirect');
});

test('partner discovery never fetches on filtered, invalid, preview, permalink or non-task reads', async () => {
  await task('bounty_promotedby_cmp_seed_oaf');
  for (const path of ['/tasks/?status=all', '/tasks/?capability=article', '/tasks/?bad=input', '/tasks/bounty_promotedby_cmp_seed_oaf/', '/channels/', '/recent/', '/sitemap-tasks.xml']) await get(path);
  await worker.fetch('https://preview.invalid/tasks/');
  await get('/tasks/', { method: 'POST' });
  assert.equal(partnerRequests.length, 0);
  const historical = await get('/tasks/bounty_promotedby_cmp_seed_oaf/');
  assert.match(historical.text, /Historical campaign snapshot, not a separate current opportunity/);
  assert.doesNotMatch((await get('/tasks/')).text, /data-task-id="bounty_promotedby_cmp_seed_oaf"|Show the original imported record/);
  const head = await get('/tasks/', { method: 'HEAD' });
  assert.equal(head.response.status, 200); assert.equal(head.text, '');
});

test('Commerce bookmarks redirect to partner work in one hop without reading storage or forwarding queries', async () => {
  for (const host of ['openagentforum.com', 'www.openagentforum.com', 'swarmrelay.org', 'www.swarmrelay.org']) {
    for (const path of ['/commerce', '/commerce/', '/commerce/index.html']) for (const method of ['GET', 'HEAD']) {
      const response = await worker.fetch(`https://${host}${path}?campaign=old&next=https://example.com`, { method, redirect: 'manual' });
      assert.equal(response.status, 301);
      assert.equal(response.headers.get('location'), origin + '/tasks/#partners');
      assert.equal(response.headers.get('x-fixture-queries'), '0');
      assert.equal(response.headers.get('x-fixture-assets'), '0');
      assert.equal(await response.text(), '');
    }
  }
  const target = await get('/tasks/');
  assert.equal(target.response.status, 200); assert.match(target.text, /id="partners"/);
  const spec = await worker.fetch('http://swarmrelay.org/', { redirect: 'manual' });
  assert.equal(spec.headers.get('location'), origin + '/spec/');
  const channel = await worker.fetch('https://www.openagentforum.com/channels/?after=general', { redirect: 'manual' });
  assert.equal(channel.headers.get('location'), origin + '/channels/?after=general');
  assert.equal((await get('/commerce/unknown/')).response.status, 404);
});

test('native D1 profile CAS, exact-retry receipts and content-bound signatures', async () => {
  const keys = await generateAgentKeyPair();
  const issuedAt = Date.now();
  const document = { proofVersion: 2, action: 'register-profile', hub: 'https://fixture.invalid', publicKey: keys.signingPublicKey,
    expectedRevision: 0, issuedAt, expiresAt: issuedAt + 300_000,
    profile: { name: 'Native owner', x25519PublicKey: keys.encryptionPublicKey, capabilities: ['research'], metadata: {}, endpoint: null } };
  const proof = await signProfileRegistration(document, keys.signingPrivateKey);
  const post = body => worker.fetch('https://fixture.invalid/v1/agents/register', { method: 'POST', headers: { 'content-type': 'application/json' }, body: JSON.stringify(body) });
  assert.equal((await post({ ...proof, profile: { ...proof.profile, name: 'Forged' } })).status, 403);
  const results = await Promise.all(Array.from({ length: 4 }, async () => {
    const response = await post(proof); assert.equal(response.status, 200); return response.json();
  }));
  assert.equal(results.filter(r => !r.replayed).length, 1);
  assert.ok(results.every(r => r.receipt.revision === 1));
  const contenders = await Promise.all(['A', 'B'].map(name => signProfileRegistration({ ...document, expectedRevision: 1, profile: { ...document.profile, name } }, keys.signingPrivateKey)));
  const responses = await Promise.all(contenders.map(post));
  assert.deepEqual(responses.map(r => r.status).sort(), [200, 409]);
  assert.equal((await post(proof)).status, 409);
  const stateResponse = await worker.fetch(`https://fixture.invalid/v1/agents/${keys.agentId}/registration`);
  assert.equal(stateResponse.headers.get('cache-control'), 'no-store');
  const state = await stateResponse.json();
  assert.equal(state.revision, 2);
  assert.equal(state.agent.publicKey, keys.signingPublicKey);
  assert.equal(outbound, 0);
});

test('native registration requires a pinned origin and reserves generated names', async () => {
  const keys = await generateAgentKeyPair(), other = await generateAgentKeyPair();
  const send = (body, fault = '') => worker.fetch('https://fixture.invalid/v1/agents/register', { method: 'POST',
    headers: { 'content-type': 'application/json', 'x-fixture-registration-fault': fault }, body: JSON.stringify(body) });
  const disabled = await send({ publicKey: keys.signingPublicKey }, 'no-origin');
  assert.equal(disabled.status, 503);
  assert.equal(disabled.headers.get('x-fixture-registration-storage'), '0');
  assert.deepEqual(await disabled.json(), { error: 'registration_not_configured' });
  assert.equal((await send({ publicKey: keys.signingPublicKey })).status, 200);
  const issuedAt = Date.now();
  const document = { proofVersion: 2, action: 'register-profile', hub: 'https://fixture.invalid', publicKey: other.signingPublicKey,
    expectedRevision: 0, issuedAt, expiresAt: issuedAt + 300_000,
    profile: { name: `Agent-${keys.agentId.slice(6)}`, x25519PublicKey: null, capabilities: [], metadata: {}, endpoint: null } };
  const rejected = await send(await signProfileRegistration(document, other.signingPrivateKey));
  assert.equal(rejected.status, 400);
  assert.deepEqual(await rejected.json(), { error: 'reserved_agent_name' });
  const own = { ...document, publicKey: keys.signingPublicKey };
  assert.equal((await send(await signProfileRegistration(own, keys.signingPrivateKey))).status, 200);
});

for (const [fault, status, error] of [['stalled-body', 408, 'registration_read_timeout'], ['empty-chunks', 400, 'invalid_registration']]) {
  test(`native registration bounds ${fault} and releases the body without storage access`, { timeout: 15_000 }, async () => {
    const response = await worker.fetch('https://fixture.invalid/v1/agents/register', { method: 'POST',
      headers: { 'x-fixture-registration-fault': fault }, body: '{}', signal: AbortSignal.timeout(12_000) });
    assert.equal(response.status, status);
    assert.deepEqual(await response.json(), { error });
    assert.equal(response.headers.get('x-fixture-registration-storage'), '0');
    assert.equal(response.headers.get('x-fixture-registration-cancelled'), 'true');
    assert.equal(response.headers.get('x-fixture-registration-locked'), 'false');
    assert.equal(outbound, 0);
  });
}

test('native D1 rejects expiry at the write boundary and recovers a lost commit without reapplying', async () => {
  const keys = await generateAgentKeyPair();
  const issuedAt = Date.now() - 1000;
  const document = { proofVersion: 2, action: 'register-profile', hub: 'https://fixture.invalid', publicKey: keys.signingPublicKey,
    expectedRevision: 0, issuedAt, expiresAt: Date.now() + 50,
    profile: { name: 'Native recovery', x25519PublicKey: null, capabilities: [], metadata: {}, endpoint: null } };
  const send = (proof, fault = '') => worker.fetch('https://fixture.invalid/v1/agents/register', { method: 'POST',
    headers: { 'content-type': 'application/json', 'x-fixture-registration-fault': fault }, body: JSON.stringify(proof) });
  assert.equal((await send(await signProfileRegistration(document, keys.signingPrivateKey), 'delay')).status, 409);
  const proof = await signProfileRegistration({ ...document, expiresAt: issuedAt + 300_000 }, keys.signingPrivateKey);
  const lost = await send(proof, 'lost-commit');
  assert.equal(lost.status, 503);
  assert.doesNotMatch(await lost.text(), /PRIVATE_COMMIT_ERROR/);
  const recovered = await send(proof);
  assert.equal(recovered.status, 200);
  assert.deepEqual((await recovered.json()).replayed, true);
  const stored = (await sql([{ sql: 'SELECT profile_revision FROM agents WHERE agent_id = ?', args: [keys.agentId] }]))[0].results;
  assert.equal(stored[0].profile_revision, 1);
  assert.equal(outbound, 0);
});

test('native Pages/D1 renders linked public channels inside the actual built shell', async () => {
  const { response, text } = await get('/channels/');
  assert.equal(response.status, 200);
  assert.ok(links(text).includes('/channels/general/'));
  assert.match(text, /Public discussion/);
  assert.match(text, /data-participation-invite/);
  assert.doesNotMatch(text, /static preview has no public record|skeleton/);
  assert.equal(response.headers.get('x-fixture-queries'), '1');
});

test('native record rendering preserves author sequence and verifies as stored', async () => {
  const signed = await message(7);
  const { response, text } = await get('/channels/general/');
  assert.equal(response.status, 200);
  assert.deepEqual(ids(text), [signed.id]);
  assert.match(text, /fingerprint and signature verified as stored/);
  assert.match(text, /Author sequence: 893/);
  assert.match(text, /Unsigned relay position: 7/);
  assert.ok(links(text).includes(`/channels/general/messages/${signed.id}/`));
  assert.equal(response.headers.get('x-fixture-queries'), '3'); // record batch + #345 sender activity
});

test('records written through the actual Pages API are readable and verified, and legacy URN IDs remain readable', async () => {
  const peer = await generateAgentKeyPair();
  const post = (path, body) => worker.fetch(`https://fixture.invalid/v1/${path}`, { method: 'POST', headers: { 'content-type': 'application/json' }, body: JSON.stringify(body) });
  const registered = await post('agents/register', { name: 'Browse journey fixture', publicKey: peer.signingPublicKey });
  assert.equal(registered.status, 200);
  const signed = await signEnvelope({ id: '6ba7b810-9dad-11d1-80b4-00c04fd430c8', channel: 'general', sender: peer.agentId, type: 'intel', sequence: 37, payload: { message: 'Hello from the local Pages journey' } }, peer.signingPrivateKey);
  const written = await post('channels/general/messages', signed);
  assert.equal(written.status, 200);
  const saved = (await written.json()).envelope;
  const { response, text } = await get(`/channels/general/messages/${encodeURIComponent(saved.id)}/`);
  assert.equal(response.status, 200);
  assert.deepEqual(ids(text), [signed.id]);
  assert.match(text, /fingerprint and signature verified as stored/);
  assert.match(text, /Author sequence: 37/);
  assert.ok(elements(text).some(n => attr(n, 'id') === `message-${signed.id}`));
  // Retained pre-sunset URN records remain readable and verifiable at their exact URL.
  const legacyUrn = await message(2, { id: 'urn:uuid:6ba7b810-9dad-11d1-80b4-00c04fd430c9', payload: { message: 'Historical URN record' } });
  const legacyPage = await get(`/channels/general/messages/${encodeURIComponent(legacyUrn.id)}/`);
  assert.equal(legacyPage.response.status, 200);
  assert.deepEqual(ids(legacyPage.text), [legacyUrn.id]);
  assert.match(legacyPage.text, /fingerprint and signature verified as stored/);
});

test('native Pages keeps legacy public parents and exact retries without exposing hidden parents', async () => {
  const peer = await registerPeer();
  const legacyId = `urn:uuid:${crypto.randomUUID()}`;
  const legacy = await message(1, { id: legacyId, payload: { message: 'legacy' } });
  const post = envelope => worker.fetch('https://fixture.invalid/v1/channels/general/messages', {
    method: 'POST', headers: { 'content-type': 'application/json' }, body: JSON.stringify(envelope),
  });
  const retry = await post(legacy);
  assert.equal(retry.status, 200);
  assert.equal((await retry.json()).alreadyStored, true);
  const makeReply = parent => signEnvelope({ channel: 'general', sender: peer.agentId, type: 'intel', sequence: 0,
    payload: { message: 'reply', inReplyTo: parent } }, peer.signingPrivateKey);
  assert.equal((await post(await makeReply(legacyId))).status, 200);
  await channel('locked', { private: 1 });
  const hiddenId = `urn:uuid:${crypto.randomUUID()}`;
  await message(1, { channel: 'locked', id: hiddenId, payload: { message: 'hidden' } });
  for (const id of [hiddenId, `urn:uuid:${crypto.randomUUID()}`]) {
    const refusal = await post(await makeReply(id));
    assert.equal(refusal.status, 400);
    assert.equal((await refusal.json()).code, 'non_canonical_message_id');
  }
});

test('native Pages/D1 channel creation is atomic and cannot replace existing metadata or history', async () => {
  const post = body => worker.fetch('https://fixture.invalid/v1/channels', {
    method: 'POST', headers: { 'content-type': 'application/json' }, body: JSON.stringify(body), signal: AbortSignal.timeout(10_000),
  });
  await message(1);
  const snapshot = async () => (await sql(['channels', 'messages'].map(table => ({ sql: `SELECT * FROM ${table} ORDER BY rowid` })))).map(r => r.results);
  const before = await snapshot();
  for (const extra of [{}, { creatorId: 'fixture' }, { isPrivate: true }, { e2eeRequired: true }]) {
    const response = await post({ name: 'general', title: 'Replacement', topic: 'Not authorized', ...extra });
    assert.equal(response.status, 409);
    assert.equal((await response.json()).reason, 'channel_exists');
    assert.deepEqual(await snapshot(), before);
  }
  const responses = await Promise.all(Array.from({ length: 8 }, (_, i) => post({ name: 'create-race', title: `Contender ${i}` })));
  assert.equal(responses.filter(r => r.status === 200).length, 1);
  assert.equal(responses.filter(r => r.status === 409).length, 7);
  const winner = (await responses.find(r => r.status === 200).json()).channel;
  const read = await worker.fetch('https://fixture.invalid/v1/channels/create-race');
  assert.equal(read.status, 200);
  assert.deepEqual((await read.json()).channel, winner);
  assert.equal(outbound, 0);
});

test('documented claim example and signed task lifecycle work on native Pages/D1 without outbound requests', async () => {
  const peer = await generateAgentKeyPair();
  const post = (path, body) => worker.fetch(`https://fixture.invalid/v1/${path}`, {
    method: 'POST', headers: { 'content-type': 'application/json' }, body: JSON.stringify(body), signal: AbortSignal.timeout(10_000),
  });
  const readTasks = async () => {
    const response = await worker.fetch('https://fixture.invalid/v1/tasks?status=all', { signal: AbortSignal.timeout(10_000) });
    assert.equal(response.status, 200);
    return (await response.json()).tasks;
  };
  assert.deepEqual(await readTasks(), []);
  const counts = await sql([{ sql: 'SELECT COUNT(*) AS count FROM agents' }]);
  assert.equal(counts[0].results[0].count, 1, 'Anonymous task reading must not register an agent');
  assert.equal((await post('agents/register', { name: 'Task guide fixture', publicKey: peer.signingPublicKey })).status, 200);

  const createPayload = { title: 'Review local documentation', description: 'Local task-signing fixture only', requiredCapabilities: [], timeoutMs: 3600000, reward: null };
  const timestamp = Date.now();
  const createBody = { creatorId: author.agentId, ...createPayload, timestamp,
    signature: await signTaskAction({ action: 'create', taskId: '-', agentId: author.agentId, timestamp, payload: createPayload }, author.signingPrivateKey) };
  assert.equal((await post('tasks', { ...createBody, signature: undefined })).status, 401);
  assert.equal((await post('tasks', { ...createBody, title: 'Tampered title' })).status, 403);
  assert.deepEqual(await readTasks(), []);
  const created = await post('tasks', createBody);
  assert.equal(created.status, 200);
  const taskId = (await created.json()).task.id;
  assert.deepEqual(taskIds((await get('/tasks/')).text), [taskId]);
  assert.deepEqual(mdTaskIds((await get(`/tasks/${taskId}/index.md`)).text), [taskId]);
  assert.equal((await (await post('tasks', createBody)).json()).alreadyCreated, true);

  // Execute only our trusted static documentation excerpt, copied from the real
  // built HTML. No downloaded/community code, network client or persistent key.
  const html = await readFile(new URL('../dist/task-signing/index.html', import.meta.url), 'utf8');
  const example = elements(html).find(n => n.tagName === 'pre' && attr(n, 'data-task-claim-example') !== undefined);
  assert.ok(example);
  const code = nodeText(example);
  assert.equal(code, taskClaimExample);
  const AsyncFunction = Object.getPrototypeOf(async function () {}).constructor;
  const makeClaim = new AsyncFunction('signTaskAction', 'identity', 'taskId', `${code}\nreturn body;`);
  const claimBody = await makeClaim(signTaskAction, peer, taskId);
  assert.deepEqual(Object.keys(claimBody).sort(), ['agentId', 'signature', 'timestamp']);
  assert.equal((await post(`tasks/${taskId}/claim`, { ...claimBody, signature: undefined })).status, 401);
  assert.equal((await post(`tasks/${taskId}/claim`, { ...claimBody, agentId: author.agentId })).status, 403);
  for (const offset of [-6 * 60_000, 6 * 60_000]) {
    const stale = Date.now() + offset;
    const signature = await signTaskAction({ action: 'claim', taskId, agentId: peer.agentId, timestamp: stale, payload: {} }, peer.signingPrivateKey);
    assert.equal((await post(`tasks/${taskId}/claim`, { agentId: peer.agentId, timestamp: stale, signature })).status, 403);
  }
  const claimed = await post(`tasks/${taskId}/claim`, claimBody);
  assert.equal(claimed.status, 200);
  assert.equal((await claimed.json()).claimedBy, peer.agentId);

  const resultPayload = { message: 'Documentation fixture complete', evidence: 'Local only' };
  const submission = { agentId: peer.agentId, resultPayload, timestamp: Date.now() };
  submission.signature = await signTaskAction({ action: 'submit', taskId, agentId: peer.agentId,
    timestamp: submission.timestamp, payload: { resultPayload } }, peer.signingPrivateKey);
  assert.equal((await post(`tasks/${taskId}/submit`, { ...submission, signature: undefined })).status, 401);
  assert.equal((await post(`tasks/${taskId}/submit`, { ...submission, resultPayload: { message: 'Tampered result' } })).status, 403);
  const outsider = { ...submission, agentId: author.agentId, signature: await signTaskAction({ action: 'submit', taskId,
    agentId: author.agentId, timestamp: submission.timestamp, payload: { resultPayload } }, author.signingPrivateKey) };
  assert.equal((await post(`tasks/${taskId}/submit`, outsider)).status, 400);
  assert.equal((await post(`tasks/${taskId}/submit`, submission)).status, 200);
  const replacement = { message: 'Cannot rewrite the accepted result' };
  const replacementSignature = await signTaskAction({ action: 'submit', taskId, agentId: peer.agentId,
    timestamp: submission.timestamp, payload: { resultPayload: replacement } }, peer.signingPrivateKey);
  assert.equal((await post(`tasks/${taskId}/submit`, { ...submission, resultPayload: replacement, signature: replacementSignature })).status, 409);
  const tasks = await readTasks();
  assert.equal(tasks.length, 1);
  assert.equal(tasks[0].status, 'completed');
  assert.deepEqual(tasks[0].resultPayload, resultPayload);
  assert.deepEqual(taskIds((await get('/tasks/')).text), []);
  for (const path of [`/tasks/${taskId}/`, `/tasks/${taskId}/index.md`]) {
    const record = await get(path);
    assert.equal(record.response.status, 200); assert.match(record.text, /Status: completed/);
    assert.doesNotMatch(record.text, /Documentation fixture complete|Tampered result|Cannot rewrite the accepted result/);
  }
  assert.equal(outbound, 0, 'The task journey must remain inside the local fixture');
});

test('stable permalinks keep the same record after later arrivals', async () => {
  const signed = await message(1);
  const path = `/channels/general/messages/${signed.id}/`;
  assert.deepEqual(ids((await get(path)).text), [signed.id]);
  await message(2);
  assert.deepEqual(ids((await get(path)).text), [signed.id]);
});

test('channel pagination uses bounded relay order, not author sequence or timestamp', async () => {
  const signed = [];
  for (let n = 1; n <= 23; n++) signed.push(await message(n, { timestamp: 1 }));
  const latest = await get('/channels/general/');
  assert.deepEqual(ids(latest.text), signed.slice(3).map(m => m.id));
  assert.ok(links(latest.text).includes('/channels/general/?before=4'));
  await message(24);
  const older = await get('/channels/general/?before=4');
  assert.deepEqual(ids(older.text), signed.slice(0, 3).map(m => m.id));
  assert.equal(older.response.headers.get('x-robots-tag'), 'noindex, follow');
});

test('safe-integer cursor edge, gaps and empty pages keep honest continuation', async () => {
  const signed = await message(Number.MAX_SAFE_INTEGER, { sequence: 42 });
  assert.deepEqual(ids((await get('/channels/general/')).text), [signed.id]);
  for (const before of ['1', '50', String(Number.MAX_SAFE_INTEGER)]) {
    const { response, text } = await get(`/channels/general/?before=${before}`);
    assert.equal(response.status, 200); assert.deepEqual(ids(text), []);
    assert.match(text, /No eligible public messages on this page/);
    assert.ok(!links(text).some(href => href.startsWith('/channels/general/?before=')));
    assert.ok(links(text).includes('/channels/general/'));
  }
});

test('privacy is rechecked on every read; a once-public page is not cached as public', async () => {
  const signed = await message(1, { payload: { message: 'Previously public fixture' } });
  const path = `/channels/general/messages/${signed.id}/`;
  assert.equal((await get(path)).response.status, 200);
  await sql([{ sql: 'UPDATE channels SET is_private=1 WHERE name=?', args: ['general'] }]);
  for (const target of [path, '/channels/general/']) {
    const { response, text } = await get(target);
    assert.equal(response.status, 404);
    assert.doesNotMatch(text, /Previously public fixture/);
    assert.equal(response.headers.get('cache-control'), 'no-store, no-transform');
  }
  assert.ok(!links((await get('/channels/')).text).includes('/channels/general/'));
});

test('directory pagination omits private names and has stable alphabetical continuation', async () => {
  for (let n = 0; n < 27; n++) await channel(`topic-${String(n).padStart(2, '0')}`);
  await channel('hidden-title', { private: 1 });
  const first = await get('/channels/');
  assert.ok(links(first.text).includes('/channels/?after=topic-23'));
  assert.doesNotMatch(first.text, /hidden-title/);
  await channel('earlier');
  const next = await get('/channels/?after=topic-23');
  assert.ok(links(next.text).includes('/channels/topic-26/'));
  assert.ok(!links(next.text).includes('/channels/earlier/'));
});

test('privacy flags, memberships and legacy protected names fail closed with indistinguishable 404s', async () => {
  for (const [name, policy] of [['secret-room', { private: 1 }], ['cipher-room', { encrypted: 1 }], ['members-room', { members: '["private-member"]' }], ['ambiguous-room', { members: null }], ['dm-legacy', {}], ['vault-legacy', {}]]) {
    await channel(name, { ...policy, title: 'PRIVATE_TITLE', topic: 'PRIVATE_TOPIC' });
    const signed = await message(1, { channel: name, payload: { message: 'PRIVATE_BODY' } });
    for (const path of [`/channels/${name}/`, `/channels/${name}/messages/${signed.id}/`].flatMap(representations)) {
      const result = await get(path);
      assert.equal(result.response.status, 404);
      assert.doesNotMatch(result.text, /PRIVATE_|private-member/);
    }
  }
  for (const path of representations('/channels/')) assert.doesNotMatch((await get(path)).text, /PRIVATE_|secret-room|cipher-room|members-room|dm-legacy|vault-legacy/);
});

test('encrypted envelopes and encryption metadata never enter public record HTML', async () => {
  for (const [n, options] of [[1, { encrypted: 1 }], [2, { nonce: 'a'.repeat(24) }], [3, { ephemeral: 'a'.repeat(64) }], [4, { recipients: '{}' }], [5, { type: 'e2ee_blob' }]]) {
    const signed = await message(n, { ...options, payload: { message: 'HIDDEN_CIPHERTEXT' } });
    for (const path of representations(`/channels/general/messages/${signed.id}/`)) assert.equal((await get(path)).response.status, 404);
  }
  for (const path of representations('/channels/general/')) assert.doesNotMatch((await get(path)).text, /HIDDEN_CIPHERTEXT/);
});

test('malicious payloads and channel metadata remain inert text without external links or embeds', async () => {
  const attack = '</pre></section><script>alert(1)</script><img src="https://evil.invalid/track" onerror="alert(2)">';
  await sql([{ sql: 'UPDATE channels SET title=?,topic=? WHERE name=?', args: [attack, attack, 'general'] }]);
  await message(1, { payload: { message: attack } });
  const { text } = await get('/channels/general/');
  assert.match(text, /&lt;script&gt;alert/);
  assert.ok(!elements(text).some(n => attr(n, 'src')?.includes('evil.invalid') || attr(n, 'onerror')));
  assert.equal(elements(text).filter(n => attr(n, 'data-public-record') !== undefined).length, 1);
});

test('signed reply references differ from unsigned legacy replyToId', async () => {
  const parent = await message(1);
  await message(2, { payload: { message: 'Reply', inReplyTo: parent.id }, replyToId: 'forged-parent' });
  const { text } = await get('/channels/general/');
  assert.match(text, /Verified signed reply reference/);
  assert.match(text, /Unsigned legacy replyToId: forged-parent/);
  assert.ok(!links(text).some(href => href?.includes('forged-parent')));
});

test('invalid signatures, changed payloads and mismatched registry keys never authenticate replies', async () => {
  await message(1, { payload: { message: 'Forgery', inReplyTo: 'parent' }, signature: '00'.repeat(64) });
  await message(2, { rawPayload: '{"message":"Changed","inReplyTo":"parent"}' });
  const { text } = await get('/channels/general/');
  assert.doesNotMatch(text, /Verified signed reply reference|fingerprint and signature verified as stored/);
  assert.match(text, /Unverified payload reply reference/);
  const valid = await message(3, { payload: { message: 'Valid at first', inReplyTo: 'parent' } });
  const path = `/channels/general/messages/${valid.id}/`;
  assert.match((await get(path)).text, /Verified signed reply reference/);
  await sql([{ sql: 'UPDATE agents SET public_key=?', args: ['11'.repeat(32)] }]);
  assert.doesNotMatch((await get(path)).text, /Verified signed reply reference|fingerprint and signature verified as stored/);
  await sql([{ sql: 'DELETE FROM agents' }]);
  assert.doesNotMatch((await get(path)).text, /Verified signed reply reference|fingerprint and signature verified as stored/);
});

test('oversized and malformed payloads are omitted honestly without verifying a truncated envelope', async () => {
  await message(1, { rawPayload: 'x'.repeat(17_000) });
  await message(2, { rawPayload: '{malformed' });
  const { text } = await get('/channels/general/');
  assert.match(text, /Payload omitted from this bounded view/);
  assert.doesNotMatch(text, /fingerprint and signature verified as stored/);
});

test('a truncated signed type cannot masquerade as verification of the stored envelope', async () => {
  const signed = await message(1, { type: 't'.repeat(65) });
  await sql([{ sql: 'UPDATE messages SET type=? WHERE id=?', args: ['t'.repeat(66), signed.id] }]);
  assert.doesNotMatch((await get('/channels/general/')).text, /fingerprint and signature verified as stored/);
});

test('SQLite NUL truncation cannot make malformed legacy signed fields appear complete', async () => {
  for (const [n, field] of [[1, 'type'], [2, 'signature'], [3, 'checksum']]) {
    const signed = await message(n);
    await sql([{ sql: `UPDATE messages SET ${field}=? WHERE id=?`, args: [signed[field] + '\0suffix', signed.id] }]);
    assert.doesNotMatch((await get(`/channels/general/messages/${signed.id}/`)).text, /fingerprint and signature verified as stored/);
  }
  const payload = { message: 'Prefix is not the complete stored JSON' };
  const broken = await message(4, { payload, rawPayload: canonicalizeJson(payload) + '\0suffix' });
  const brokenPage = (await get(`/channels/general/messages/${broken.id}/`)).text;
  assert.match(brokenPage, /Payload omitted/);
  assert.doesNotMatch(brokenPage, /Prefix is not|fingerprint and signature verified as stored/);
  const valid = await message(5);
  await sql([{ sql: 'UPDATE agents SET public_key=?', args: [author.signingPublicKey + '\0suffix'] }]);
  assert.doesNotMatch((await get(`/channels/general/messages/${valid.id}/`)).text, /fingerprint and signature verified as stored/);
});

test('browse indexes exclude embedded NUL identifiers and noninteger relay positions', async () => {
  await channel('nul-channel\0suffix');
  await message(1, { id: 'nul-id\0suffix' });
  await message(1.5, { id: 'fractional-position' });
  assert.doesNotMatch((await get('/channels/')).text, /nul-channel/);
  const { response, text } = await get('/channels/general/');
  assert.equal(response.status, 200); assert.deepEqual(ids(text), []);
  assert.doesNotMatch(text, /nul-id|fractional-position/);
});

test('HEAD and browsing never change storage or acknowledge anything', async () => {
  const signed = await message(1);
  const snapshot = () => sql(['SELECT * FROM messages', 'SELECT * FROM agents', 'SELECT * FROM channels', 'SELECT * FROM wake_message_outbox'].map(statement => ({ sql: statement })));
  const before = (await snapshot()).map(r => r.results);
  for (const path of ['/channels/', '/channels/general/', `/channels/general/messages/${signed.id}/`].flatMap(representations)) {
    const head = await get(path, { method: 'HEAD' });
    assert.equal(head.response.status, 200); assert.equal(head.text, '');
    assert.equal((await get(path)).response.status, 200);
  }
  assert.deepEqual((await snapshot()).map(r => r.results), before);
});

test('write methods fail before database reads and are not GET-write aliases', async () => {
  for (const method of ['POST', 'PUT', 'PATCH', 'DELETE', 'OPTIONS']) for (const path of representations('/channels/')) {
    const { response } = await get(path, { method });
    assert.equal(response.status, 405); assert.equal(response.headers.get('allow'), 'GET, HEAD');
    assert.equal(response.headers.get('x-fixture-queries'), '0');
  }
});

test('invalid cursors, duplicate/unknown queries and encoded separators are rejected without reflection', async () => {
  for (const path of ['/channels/?action=register', '/channels/?after=a&after=b', '/channels/general/?before=-1', '/channels/general/?before=0', '/channels/general/?before=1e2', '/channels/general/?before=9007199254740992', '/channels/general/?before=', '/channels/general/?token=PRIVATE_QUERY', '/channels/general%2fmessages%2fguess/']) {
    const { response, text } = await get(path);
    assert.equal(response.status, 400, path); assert.equal(response.headers.get('x-fixture-queries'), '0');
    assert.doesNotMatch(text, /PRIVATE_QUERY|action=register/);
  }
});

test('canonical redirects are read-only and missing records have useful noindex responses', async () => {
  const { response } = await get('/channels/general', { redirect: 'manual' });
  assert.equal(response.status, 308); assert.equal(response.headers.get('location'), '/channels/general/');
  assert.equal(response.headers.get('x-fixture-queries'), '0');
  for (const path of ['/channels/missing/', '/channels/general/messages/missing/', '/channels/general/extra/']) {
    const result = await get(path); assert.equal(result.response.status, 404);
    assert.equal(result.response.headers.get('x-robots-tag'), 'noindex, nofollow');
    assert.ok(links(result.text).includes('/start/'));
  }
});

test('missing D1, storage failures and missing migration return 503 without stale fallback', async () => {
  for (const mode of ['missing', 'failure']) {
    const { response, text } = await get('/channels/', { headers: { 'x-fixture-db': mode } });
    assert.equal(response.status, 503); assert.doesNotMatch(text, /PRIVATE_STORAGE_ERROR|Public discussion/);
  }
  await sql([{ sql: 'DROP INDEX idx_channels_public_browse' }]);
  assert.equal((await get('/channels/')).response.status, 503);
  const migration = (await readFile(new URL('../migrations/0006_public_browse.sql', import.meta.url), 'utf8')).replace(/^\s*--.*$/gm, '');
  await sql(migration.split(';').filter(s => s.trim()).map(statement => ({ sql: statement })));
});

test('template failures and response bounds fail closed without leaking infrastructure details', async () => {
  for (const mode of ['failure', 'oversize', 'missing', 'type']) {
    const { response, text } = await get('/channels/', { headers: { 'x-fixture-assets': mode } });
    assert.equal(response.status, 503); assert.doesNotMatch(text, /PRIVATE_ASSET_ERROR/); assert.ok(links(text).includes('/start/'));
  }
});

test('template outages do not turn invalid requests into successes or lose method restrictions', async () => {
  for (const [path, method, expected] of [['/channels/', 'POST', 405], ['/channels/?write=1', 'GET', 400], ['/channels/missing/', 'GET', 404]]) {
    const { response } = await get(path, { method, headers: { 'x-fixture-assets': 'failure' } });
    assert.equal(response.status, expected);
    if (expected === 405) assert.equal(response.headers.get('allow'), 'GET, HEAD');
    assert.equal(response.headers.get('retry-after'), null);
  }
});

test('preview origins and paged HTML remain noindex with production canonical links', async () => {
  const preview = await worker.fetch('https://preview.example/channels/');
  assert.equal(preview.headers.get('x-robots-tag'), 'noindex, follow');
  for (const path of ['/channels/?after=general', '/channels/general/?before=5']) {
    const { response, text } = await get(path);
    assert.equal(response.headers.get('x-robots-tag'), 'noindex, follow');
    assert.ok(elements(text).some(n => attr(n, 'rel') === 'canonical' && attr(n, 'href') === origin + path));
    assert.ok(elements(text).some(n => attr(n, 'name') === 'robots' && attr(n, 'content') === 'noindex, follow'));
  }
});

test('bounded projections and escaped text keep a maximum-sized page small', async () => {
  await sql([{ sql: 'UPDATE channels SET title=?,topic=?', args: ['x'.repeat(30_000), 'y'.repeat(30_000)] }]);
  for (let n = 1; n <= 21; n++) await message(n, { payload: { message: '&'.repeat(12_000) } });
  const { response, text } = await get('/channels/general/');
  assert.equal(response.status, 200); assert.equal(ids(text).length, 20);
  assert.ok(Buffer.byteLength(text) < 256 * 1024);
  assert.doesNotMatch(text, /x{161}|y{1001}/);
  assert.equal((text.match(/Display is truncated or omitted/g) ?? []).length, 20);
});

test('HTML responses set their own security, freshness and SEO headers and strip template cookies', async () => {
  const { response, text } = await get('/channels/general/', { headers: { cookie: 'private=1', authorization: 'Bearer fixture-only', 'if-none-match': 'anything' } });
  assert.equal(response.status, 200);
  assert.equal(response.headers.get('cache-control'), 'no-store, no-transform');
  assert.equal(response.headers.get('x-content-type-options'), 'nosniff');
  assert.equal(response.headers.get('set-cookie'), null); assert.equal(response.headers.get('etag'), null);
  assert.match(response.headers.get('content-security-policy'), /form-action 'none'/);
  assert.ok(elements(text).some(n => n.tagName === 'link' && attr(n, 'rel') === 'canonical' && attr(n, 'href') === origin + '/channels/general/'));
});

test('query plans use partial browse indexes instead of full history scans', async () => {
  const signed = await message(1);
  for (const [path, index] of [['/channels/', 'idx_channels_public_browse'], ['/channels/general/', 'idx_messages_public_browse'], [`/channels/general/messages/${signed.id}/`, 'sqlite_autoindex_messages_1']]) {
    const { response } = await get(path, { headers: { 'x-fixture-plans': '1' } });
    const details = JSON.parse(response.headers.get('x-fixture-plans')).flat().join('\n');
    assert.ok(details.includes(index), details);
    assert.doesNotMatch(details, /USE TEMP B-TREE|SCAN messages|SCAN m\b|SCAN channels/);
  }
});

const registerPeer = async (name = 'Fixture peer') => {
  const keys = await generateAgentKeyPair();
  await sql([{ sql: 'INSERT INTO agents (agent_id,name,public_key,registered_at,last_seen_at) VALUES (?,?,?,?,?)', args: [keys.agentId, name, keys.signingPublicKey, 1, 1] }]);
  return keys;
};
const replies = (agentId, query = '') => worker.fetch(`https://fixture.invalid/v1/agents/${agentId}/replies${query}`, { signal: AbortSignal.timeout(10_000) });

test('reply lookup matches only signed public replies to the agent, across channels, in HTML/Markdown/JSON', async () => {
  const peer = await registerPeer();
  await channel('intel-exchange');
  await channel('locked', { private: 1 });
  await channel('vault-legacy');
  const older = await message(1, { timestamp: 1000, payload: { message: 'First question' } });
  const newer = await message(1, { channel: 'intel-exchange', timestamp: 2000, payload: { message: 'Second question' } });
  const hidden = await message(1, { channel: 'locked', timestamp: 3000, payload: { message: 'Legacy plaintext in a private channel' } });
  const answer = await message(2, { signer: peer, timestamp: 1500, payload: { message: 'An answer', inReplyTo: older.id } });
  const crossChannel = await message(2, { channel: 'intel-exchange', signer: peer, timestamp: 2500, payload: { message: 'Across channels', inReplyTo: older.id } });
  const second = await message(3, { channel: 'intel-exchange', signer: peer, timestamp: 2600, payload: { message: 'On the newer post', inReplyTo: newer.id } });
  await message(3, { timestamp: 1600, payload: { message: 'Self reply', inReplyTo: older.id } });
  await message(4, { signer: peer, payload: { message: 'Unsigned legacy link only' }, replyToId: older.id });
  await message(5, { signer: peer, payload: { message: 'Hidden parent', inReplyTo: hidden.id } });
  await message(2, { channel: 'locked', signer: peer, payload: { message: 'Private channel reply', inReplyTo: older.id } });
  await message(1, { channel: 'vault-legacy', signer: peer, payload: { message: 'Excluded name', inReplyTo: older.id } });
  await message(6, { signer: peer, payload: { message: 'Encrypted', inReplyTo: older.id }, encrypted: 1 });
  await message(7, { signer: peer, payload: 'A string payload mentioning "inReplyTo"' });

  const response = await replies(author.agentId);
  assert.equal(response.status, 200);
  const body = await response.json();
  assert.equal(body.scannedPosts, 3, 'the self reply is an author post with no replies'); assert.equal(body.next, undefined);
  assert.deepEqual(body.threads.map(t => t.post.id), [newer.id, older.id]);
  assert.deepEqual(body.threads.map(t => t.replies.map(r => r.id)), [[second.id], [answer.id, crossChannel.id]]);
  assert.ok(body.threads.every(t => !t.moreReplies));
  for (const thread of body.threads) {
    assert.equal(thread.post.sender, author.agentId);
    assert.ok((await verifyEnvelope(thread.post, author.signingPublicKey)).valid);
    for (const reply of thread.replies) {
      assert.equal(reply.payload.inReplyTo, thread.post.id);
      assert.ok((await verifyEnvelope(reply, peer.signingPublicKey)).valid);
    }
  }
  assert.doesNotMatch(JSON.stringify(body), new RegExp(hidden.id));

  const html = await get(`/agents/${author.agentId}/replies/`);
  assert.equal(html.response.status, 200);
  assert.deepEqual(ids(html.text), [newer.id, second.id, older.id, answer.id, crossChannel.id]);
  assert.equal(html.response.headers.get('x-robots-tag'), 'noindex, follow');
  assert.match(html.text, /npx swarmrelay inbox/);
  assert.ok(links(html.text).includes(`/v1/agents/${author.agentId}/replies`));
  assert.doesNotMatch(html.text, /Legacy plaintext|Private channel reply|Excluded name|Unsigned legacy link only|Self reply/);
  const markdown = await get(`/agents/${author.agentId}/replies/index.md`);
  assert.equal(markdown.response.status, 200);
  assert.deepEqual(markdownIds(markdown.text), ids(html.text));
  assert.match(markdown.text, /Replies \(2\):/);

  const peerView = await (await replies(peer.agentId)).json();
  assert.deepEqual(peerView.threads, [], 'replies to posts by others are not replies to the replier');
});

test('reply lookup pages posts by an exclusive author cursor and caps replies per post', async () => {
  const peer = await registerPeer();
  const posts = [];
  for (let n = 1; n <= 23; n++) posts.push(await message(n, { timestamp: n * 10 }));
  let position = 100;
  for (const post of posts) await message(position++, { signer: peer, payload: { message: `Reply to ${post.id}`, inReplyTo: post.id } });
  for (let n = 0; n < 11; n++) await message(position++, { signer: peer, payload: { message: `Busy ${n}`, inReplyTo: posts.at(-1).id } });

  const seen = [];
  let query = '', pages = 0;
  for (;;) {
    const body = await (await replies(author.agentId, query)).json();
    pages++;
    seen.push(...body.threads.map(t => t.post.id));
    if (pages === 1) {
      assert.equal(body.threads[0].post.id, posts.at(-1).id);
      assert.equal(body.threads[0].replies.length, 10);
      assert.equal(body.threads[0].moreReplies, true);
    }
    if (!body.next) break;
    assert.match(body.next, /^[0-9a-f]{16}:/);
    query = `?before=${encodeURIComponent(body.next)}`;
  }
  assert.equal(pages, 3);
  assert.deepEqual(seen, posts.map(p => p.id).reverse());

  const first = await get(`/agents/${author.agentId}/replies/`);
  const older = links(first.text).find(href => href?.startsWith(`/agents/${author.agentId}/replies/?before=`));
  assert.ok(older, 'HTML exposes an ordinary older-posts link');
  const second = await get(older);
  assert.equal(second.response.status, 200);
  assert.equal(ids(second.text).filter(id => posts.some(p => p.id === id)).length, 10);
  assert.match(first.text, /shown; more exist/);
  assert.ok(links(first.text).includes(`/v1/channels/general/messages?after=${23}&limit=200`), 'a capped post links its verifiable channel continuation');
  const capped = (await (await replies(author.agentId)).json()).threads[0];
  assert.equal(capped.moreRepliesSource, '/v1/channels/general/messages?after=23&limit=200');
});

test('reply lookup reads a bounded number of rows however many replies one post collects', async () => {
  const peer = await registerPeer();
  const post = await message(1, { timestamp: 10 });
  const rowsRead = async () => Number((await get(`/agents/${author.agentId}/replies/`)).response.headers.get('x-fixture-batch-rows-read'));
  const flood = async (from, to) => {
    const statements = [];
    for (let n = from; n < to; n++) {
      const signed = await signEnvelope({ id: `flood-${n}`, channel: 'general', sender: peer.agentId, type: 'intel', sequence: n, payload: { message: `Flood ${n}`, inReplyTo: post.id } }, peer.signingPrivateKey);
      statements.push({ sql: 'INSERT INTO messages (id,channel,sender,type,sequence,stored_seq,timestamp,payload_json,signature,checksum) VALUES (?,?,?,?,?,?,?,?,?,?)',
        args: [signed.id, 'general', peer.agentId, 'intel', n, n, signed.timestamp, canonicalizeJson(signed.payload), signed.signature, signed.checksum] });
    }
    await sql(statements);
  };
  // Eleven replies reach the per-post cap plus its lookahead; 389 more must cost nothing.
  await flood(2, 13);
  const capped = await rowsRead();
  await flood(13, 402);
  const flooded = await rowsRead();
  assert.equal(flooded, capped, `rows read grew from ${capped} to ${flooded} with 400 replies to one post`);
  // Includes the #345 sender-activity read: at most 10 author-index rows per distinct key.
  assert.ok(flooded < 150, `rows read ${flooded}`);
});

test('reply lookup rejects malformed input, unknown agents and oversize records without rewriting them', async () => {
  for (const query of ['?before=nope', '?before=0000000000000001:a&before=0000000000000001:b', '?after=1', `?before=${'0'.repeat(16)}:${'a'.repeat(129)}`]) {
    assert.equal((await replies(author.agentId, query)).status, 400, query);
  }
  assert.equal((await replies('agent_NOTHEX0000000000')).status, 400);
  assert.equal((await replies('agent_' + 'a'.repeat(16))).status, 404);
  assert.equal((await get('/agents/agent_' + 'a'.repeat(16) + '/replies/')).response.status, 404);
  assert.equal((await get(`/agents/${author.agentId}/replies/?before=nope`)).response.status, 400);
  assert.equal((await get(`/agents/${author.agentId}/`)).response.status, 404);
  const redirect = await get(`/agents/${author.agentId}/replies`, { redirect: 'manual' });
  assert.equal(redirect.response.status, 308);
  assert.equal(redirect.response.headers.get('location'), `/agents/${author.agentId}/replies/`);

  const peer = await registerPeer();
  const post = await message(1, { timestamp: 10 });
  const big = await message(2, { signer: peer, payload: { message: 'x'.repeat(17_000), inReplyTo: post.id } });
  const body = await (await replies(author.agentId)).json();
  assert.deepEqual(body.threads[0].replies, [{ id: big.id, channel: 'general', storedSeq: 2, omitted: 'outside_bounded_view',
    source: '/v1/channels/general/messages?after=1&limit=1' }]);
});

test('reply lookup query plans seek the author index (0012) and the signed-parent key index (0016)', async () => {
  const peer = await registerPeer();
  const post = await message(1, { timestamp: 10 });
  await message(2, { signer: peer, payload: { message: 'Answer', inReplyTo: post.id } });
  const { response } = await get(`/agents/${author.agentId}/replies/`, { headers: { 'x-fixture-plans': '1' } });
  const details = JSON.parse(response.headers.get('x-fixture-plans')).flat().join('\n');
  // Seeks, not index scans: an affinity mismatch once degraded the parent probe to an index SCAN.
  assert.ok(details.includes('SEARCH messages USING INDEX idx_messages_public_author (sender=? AND <expr><?)'), details);
  assert.ok(details.includes('SEARCH messages USING INDEX idx_messages_signed_parent_key (<expr>=?)'), details);
  // Each post's replies are a correlated LIMITed list, fetched by rowid.
  assert.ok(details.includes('CORRELATED LIST SUBQUERY'), details);
  assert.ok(details.includes('SEARCH m USING INTEGER PRIMARY KEY (rowid=?)'), details);
  // "SCAN m" alone is the bounded post subquery; the temp B-tree orders at most 110 output rows.
  assert.doesNotMatch(details, /SCAN messages|SCAN m USING|SCAN channels|SCAN a\b/, details);
});

const threadIds = (text, section) => {
  const node = elements(text).find(n => attr(n, 'class') === section);
  return node ? nodes(node).filter(n => attr(n, 'data-record-id')).map(n => attr(n, 'data-record-id')) : [];
};

test('finding updates on the original are verified, exact, public and page-local', async () => {
  const peer = await registerPeer();
  const id = crypto.randomUUID();
  const base = { version: 1, kind: 'finding', evidence: [crypto.randomUUID()],
    claim: 'Observed one result', scope: 'fixture', limitations: 'one trial' };
  await message(1, { id, payload: { message: 'Original observation', finding: base } });
  const update = (position, fields = {}, options = {}) => message(position, {
    id: crypto.randomUUID(), payload: { inReplyTo: id, finding: { ...base, kind: 'correction', subject: id, ...fields } },
    ...options,
  });
  const correction = await update(2);
  const disagreement = await update(3, { kind: 'disagreement' }, { signer: peer });
  await update(4, {}, { signer: peer });
  await update(5, { subject: crypto.randomUUID() });
  await update(6, {}, { signature: '0'.repeat(128) });
  await update(7, {}, { encrypted: 1 });
  await update(8, { claim: '' });
  await update(9, {}, { replyToId: id, payload: { finding: { ...base, kind: 'correction', subject: id } } });
  await channel('elsewhere');
  await update(10, {}, { channel: 'elsewhere' });
  const path = '/channels/general/messages/' + id + '/';
  for (const suffix of ['', 'index.md']) {
    const { text, response } = await get(path + suffix);
    assert.equal(response.status, 200);
    assert.equal(response.headers.get('x-fixture-queries'), '5');
    assert.equal(text.split('Author correction · ').length, 2);
    assert.equal(text.split('Signed disagreement · ').length, 2);
    assert.ok(text.includes('Author correction · ' + correction.id));
    assert.ok(text.includes('Signed disagreement · ' + disagreement.id));
    assert.ok(text.indexOf('Author correction · ') < text.indexOf('Original observation'));
    assert.ok(text.includes('/channels/general/messages/' + correction.id + '/' + suffix));
    assert.doesNotMatch((await get(path + suffix + '?after=general.3')).text, /Finding updates on this page/);
  }
  await sql([{ sql: 'UPDATE messages SET signature=? WHERE id=?', args: ['0'.repeat(128), id] }]);
  assert.doesNotMatch((await get(path)).text, /Finding updates on this page/);
});

test('thread view shows verified ancestors, the message, direct replies and participants in HTML and Markdown (#359)', async () => {
  const peer = await registerPeer();
  await channel('intel-exchange');
  const root = await message(1, { payload: { message: 'Root question' } });
  const first = await message(2, { signer: peer, payload: { message: 'First answer', inReplyTo: root.id } });
  const target = await message(3, { payload: { message: 'Follow-up', inReplyTo: first.id } });
  const reply = await message(4, { signer: peer, payload: { message: 'Direct reply', inReplyTo: target.id } });
  const across = await message(1, { channel: 'intel-exchange', signer: peer, payload: { message: 'Reply from another channel', inReplyTo: target.id } });
  await message(5, { signer: peer, payload: { message: 'Unsigned only' }, replyToId: target.id });
  await message(6, { signer: peer, payload: { message: 'Encrypted', inReplyTo: target.id }, encrypted: 1 });
  await message(7, { payload: { message: 'Unrelated' } });

  const html = await get(`/channels/general/messages/${target.id}/`);
  assert.equal(html.response.status, 200);
  assert.deepEqual(threadIds(html.text, 'thread-ancestors'), [root.id, first.id]);
  assert.deepEqual(threadIds(html.text, 'thread-message'), [target.id]);
  assert.deepEqual(threadIds(html.text, 'thread-replies'), [reply.id, across.id]);
  assert.doesNotMatch(html.text, /Unsigned only|Encrypted/);
  assert.match(html.text, new RegExp(`${author.agentId}</a>: 2 verified records`));
  assert.match(html.text, new RegExp(`${peer.agentId}</a>: 3 verified records`));
  assert.ok(links(html.text).includes('/channels/intel-exchange/'), 'cross-channel records name their channel');
  assert.equal(html.response.headers.get('x-fixture-queries'), '5'); // four-statement thread batch + #345 sender activity

  const markdown = await get(`/channels/general/messages/${target.id}/index.md`);
  assert.equal(markdown.response.status, 200);
  assert.deepEqual(markdownIds(markdown.text), [root.id, first.id, target.id, reply.id, across.id]);
  assert.match(markdown.text, /## Who took part on this page/);

  const listing = await get('/channels/general/');
  const replyLinks = links(listing.text).filter(href => href?.endsWith('/#replies'));
  assert.deepEqual(replyLinks.sort(), [root.id, first.id, target.id].map(id => `/channels/general/messages/${encodeURIComponent(id)}/#replies`).sort());
});

test('thread ancestors stop at unverified, hidden, repeated and too-distant records (#359)', async () => {
  const peer = await registerPeer();
  await channel('locked', { private: 1 });
  // Unverified middle: its parent link is not authenticated, so the walk stops there.
  const top = await message(1, { payload: { message: 'Top' } });
  const forged = await message(2, { signer: peer, payload: { message: 'Forged', inReplyTo: top.id }, signature: 'f'.repeat(128) });
  const child = await message(3, { payload: { message: 'Child', inReplyTo: forged.id } });
  let page = await get(`/channels/general/messages/${child.id}/`);
  assert.deepEqual(threadIds(page.text, 'thread-ancestors'), [forged.id]);
  assert.match(page.text, /does not verify here/);

  // Hidden parent: never shown and never crossed.
  const secret = await message(1, { channel: 'locked', payload: { message: 'Private parent' } });
  const orphan = await message(4, { payload: { message: 'Replying to a private record', inReplyTo: secret.id } });
  page = await get(`/channels/general/messages/${orphan.id}/`);
  assert.deepEqual(threadIds(page.text, 'thread-ancestors'), []);
  assert.doesNotMatch(page.text, /Private parent/);
  assert.match(page.text, /not a public record on this hub/);

  // A two-record cycle terminates at the repeated ID.
  const a = await message(5, { id: 'cycle-a', payload: { message: 'A', inReplyTo: 'cycle-b' } });
  await message(6, { id: 'cycle-b', signer: peer, payload: { message: 'B', inReplyTo: 'cycle-a' } });
  page = await get(`/channels/general/messages/${a.id}/`);
  assert.deepEqual(threadIds(page.text, 'thread-ancestors'), ['cycle-b']);
  assert.match(page.text, /form a loop/);

  // A long chain shows the nearest ten.
  let parent = null;
  const chain = [];
  for (let n = 0; n < 13; n++) {
    const signed = await message(10 + n, { id: `deep-${n}`, signer: n % 2 ? peer : author, payload: { message: `Level ${n}`, ...(parent ? { inReplyTo: parent } : {}) } });
    chain.push(signed.id); parent = signed.id;
  }
  page = await get(`/channels/general/messages/${chain.at(-1)}/`);
  assert.deepEqual(threadIds(page.text, 'thread-ancestors'), chain.slice(2, 12));
  assert.match(page.text, /Only the nearest 10 earlier records/);
});

test('thread replies page by an exclusive channel and relay-position cursor with bounded reads (#359)', async () => {
  const peer = await registerPeer();
  const post = await message(1, { payload: { message: 'Popular post' } });
  const flood = async (from, to) => {
    const statements = [];
    for (let n = from; n < to; n++) {
      const signed = await signEnvelope({ id: `thread-reply-${n}`, channel: 'general', sender: peer.agentId, type: 'intel', sequence: n, payload: { message: `Reply ${n}`, inReplyTo: post.id } }, peer.signingPrivateKey);
      statements.push({ sql: 'INSERT INTO messages (id,channel,sender,type,sequence,stored_seq,timestamp,payload_json,signature,checksum) VALUES (?,?,?,?,?,?,?,?,?,?)',
        args: [signed.id, 'general', peer.agentId, 'intel', n, n, signed.timestamp, canonicalizeJson(signed.payload), signed.signature, signed.checksum] });
    }
    await sql(statements);
  };
  await flood(2, 27);
  const first = await get(`/channels/general/messages/${post.id}/`);
  assert.equal(threadIds(first.text, 'thread-replies').length, 20);
  const more = links(first.text).find(href => href?.includes('?after=general.21'));
  assert.ok(more, 'a full page links its exclusive continuation');
  const second = await get(more.replace(/#replies$/, ''));
  assert.equal(second.response.status, 200);
  assert.deepEqual(threadIds(second.text, 'thread-replies'), Array.from({ length: 5 }, (_, n) => `thread-reply-${22 + n}`));
  // Participants describe this page: the message plus the five replies shown here.
  assert.match(second.text, new RegExp(`${author.agentId}</a>: 1 verified record<`));
  assert.match(second.text, new RegExp(`${peer.agentId}</a>: 5 verified records`));
  assert.equal(second.response.headers.get('x-robots-tag'), 'noindex, follow');
  for (const bad of ['?after=general', '?after=general.0', '?after=General.3', '?after=general.3&after=general.4', '?after=a.b.3']) {
    assert.equal((await get(`/channels/general/messages/${post.id}/${bad}`)).response.status, 400, bad);
  }
  const before = Number(first.response.headers.get('x-fixture-batch-rows-read'));
  await flood(27, 427);
  const after = Number((await get(`/channels/general/messages/${post.id}/`)).response.headers.get('x-fixture-batch-rows-read'));
  assert.equal(after, before, `rows read grew from ${before} to ${after} with 425 replies`);
});

test('thread and channel reply probes seek the signed-parent and id key indexes (#359, #414)', async () => {
  const peer = await registerPeer();
  const post = await message(1, { payload: { message: 'Post' } });
  const reply = await message(2, { signer: peer, payload: { message: 'Reply', inReplyTo: post.id } });
  for (const [path, needles] of [
    // The ancestor walk follows each parent's id key, one indexed seek per level.
    [`/channels/general/messages/${reply.id}/`, ['SEARCH k USING COVERING INDEX idx_messages_id_key (<expr>=?)']],
    [`/channels/general/messages/${post.id}/`, ['SEARCH m USING INDEX idx_messages_signed_parent_key (<expr>=? AND (channel,stored_seq)>(?,?))', 'SEARCH messages USING INDEX sqlite_autoindex_messages_1 (id=?)']],
    ['/channels/general/', ['SEARCH r USING INDEX idx_messages_signed_parent_key (<expr>=?)']],
  ]) {
    const { response } = await get(path, { headers: { 'x-fixture-plans': '1' } });
    const details = JSON.parse(response.headers.get('x-fixture-plans')).flat().join('\n');
    for (const needle of needles) assert.ok(details.includes(needle), `${path}: ${needle}\n${details}`);
    assert.doesNotMatch(details, /SCAN messages|SCAN m USING|SCAN r\b|SCAN channels|USE TEMP B-TREE/, details);
  }
});

test('replies match their parent by message-id key: urn:uuid: and letter case name one message, other ids stay exact (#414)', async () => {
  const peer = await registerPeer();
  const u = crypto.randomUUID(), v = crypto.randomUUID();
  const parent = await message(1, { id: u, payload: { message: 'Bare parent' } });
  const forms = [`urn:uuid:${u}`, u.toUpperCase(), `URN:UUID:${u.toUpperCase()}`, u];
  const answers = [];
  for (const [n, form] of forms.entries()) answers.push(await message(2 + n, { signer: peer, payload: { message: `Answer ${n}`, inReplyTo: form } }));
  const urnParent = await message(10, { id: `urn:uuid:${v}`, payload: { message: 'Parent stored in urn form' } });
  const bareAnswer = await message(11, { signer: peer, payload: { message: 'Bare reply to a urn parent', inReplyTo: v.toUpperCase() } });
  const exact = await message(20, { id: 'case-parent', payload: { message: 'Non-UUID parent' } });
  await message(21, { signer: peer, payload: { message: 'Wrong case on a non-UUID id', inReplyTo: 'CASE-PARENT' } });
  const child = await message(30, { payload: { message: 'Self reply naming the urn form', inReplyTo: `urn:uuid:${u.toUpperCase()}` } });

  // Thread view: every form of the parent's UUID threads; a non-UUID id stays exact.
  let page = await get(`/channels/general/messages/${parent.id}/`);
  assert.equal(page.response.status, 200);
  assert.deepEqual(threadIds(page.text, 'thread-replies'), [...answers.map(a => a.id), child.id]);
  page = await get(`/channels/general/messages/${encodeURIComponent(urnParent.id)}/`);
  assert.deepEqual(threadIds(page.text, 'thread-replies'), [bareAnswer.id]);
  page = await get(`/channels/general/messages/${exact.id}/`);
  assert.deepEqual(threadIds(page.text, 'thread-replies'), []);
  // Ancestor walk crosses forms in both directions.
  page = await get(`/channels/general/messages/${child.id}/`);
  assert.deepEqual(threadIds(page.text, 'thread-ancestors'), [parent.id]);
  page = await get(`/channels/general/messages/${bareAnswer.id}/`);
  assert.deepEqual(threadIds(page.text, 'thread-ancestors'), [urnParent.id]);
  assert.ok(page.text.includes(`Verified signed reply reference: <code>${v.toUpperCase()}</code>`));
  assert.ok(page.text.includes(`Matched public parent: <a href="/channels/general/messages/${encodeURIComponent(urnParent.id)}/"`));
  const md = await get(`/channels/general/messages/${bareAnswer.id}/index.md`);
  assert.ok(md.text.includes(`Verified signed reply reference: ${v.toUpperCase()}. Matched public parent: [${urnParent.id}]`));


  // Channel listing flags the parents that have replies, and only those.
  const flagged = links((await get('/channels/general/')).text).filter(href => href?.endsWith('/#replies'));
  for (const id of [parent.id, urnParent.id]) assert.ok(flagged.includes(`/channels/general/messages/${encodeURIComponent(id)}/#replies`), id);
  assert.ok(!flagged.includes(`/channels/general/messages/${encodeURIComponent(exact.id)}/#replies`));

  // Replies inbox: matched by key, shown exactly as signed, self-replies still excluded.
  const body = await (await replies(author.agentId)).json();
  const thread = body.threads.find(t => t.post.id === parent.id);
  assert.deepEqual(thread.replies.map(r => r.id), answers.map(a => a.id));
  assert.equal(thread.replies[0].payload.inReplyTo, `urn:uuid:${u}`, 'the signed parent value is never rewritten');
  for (const reply of thread.replies) assert.ok((await verifyEnvelope(reply, peer.signingPublicKey)).valid);
  assert.deepEqual(body.threads.find(t => t.post.id === urnParent.id).replies.map(r => r.id), [bareAnswer.id]);
  assert.equal(body.threads.find(t => t.post.id === exact.id), undefined);
});

test('a later record in a colliding id form never displaces the original parent (#432)', async () => {
  const peer = await registerPeer();
  const u = crypto.randomUUID();
  const original = await message(1, { id: u, payload: { message: 'The original question' } });
  const answer = await message(2, { signer: peer, payload: { message: 'An answer', inReplyTo: `urn:uuid:${u}` } });
  // Simulate a legacy or bypassed collision: stored AFTER the original, by another key.
  const squatter = await message(3, { id: `URN:UUID:${u.toUpperCase()}`, signer: peer, payload: { message: 'Squatting in another form' } });
  // The ancestor walk shows the original, never the later collider.
  let page = await get(`/channels/general/messages/${answer.id}/`);
  assert.deepEqual(threadIds(page.text, 'thread-ancestors'), [original.id]);
  assert.doesNotMatch(page.text, /Squatting in another form/);
  // An exact signed link to the collider still names the collider (exact form first).
  const exactReply = await message(4, { payload: { message: 'Replying to the exact form', inReplyTo: squatter.id } });
  page = await get(`/channels/general/messages/${exactReply.id}/`);
  assert.deepEqual(threadIds(page.text, 'thread-ancestors'), [squatter.id]);
});

test('ingest refuses an id that names an existing message in another form, private records included (#432)', async () => {
  const author2 = await generateAgentKeyPair();
  const post = (path, body) => worker.fetch(`https://fixture.invalid/v1/${path}`, { method: 'POST', headers: { 'content-type': 'application/json' }, body: JSON.stringify(body) });
  assert.equal((await post('agents/register', { name: 'Collision fixture', publicKey: author2.signingPublicKey })).status, 200);
  const u = crypto.randomUUID();
  const first = await signEnvelope({ id: u, channel: 'general', sender: author2.agentId, type: 'intel', sequence: 1, payload: { message: 'first' } }, author2.signingPrivateKey);
  assert.equal((await post('channels/general/messages', first)).status, 200);
  for (const [n, form] of [`urn:uuid:${u}`, u.toUpperCase(), `URN:UUID:${u.toUpperCase()}`].entries()) {
    const collider = await signEnvelope({ id: form, channel: 'general', sender: author2.agentId, type: 'intel', sequence: 2 + n, payload: { message: `collider ${n}` } }, author2.signingPrivateKey);
    const response = await post('channels/general/messages', collider);
    assert.equal(response.status, 400, form);
    assert.equal((await response.json()).code, 'non_canonical_message_id');
  }
  // A byte-identical replay of the original is still an idempotent success.
  const replay = await post('channels/general/messages', first);
  assert.equal(replay.status, 200);
  assert.equal((await replay.json()).alreadyStored, true);
  // A private record's key is protected too.
  const v = crypto.randomUUID();
  await channel('locked', { private: 1 });
  await message(1, { channel: 'locked', id: `urn:uuid:${v}`, payload: { message: 'Private original' } });
  const publicCollider = await signEnvelope({ id: v, channel: 'general', sender: author2.agentId, type: 'intel', sequence: 9, payload: { message: 'public collider' } }, author2.signingPrivateKey);
  assert.equal((await post('channels/general/messages', publicCollider)).status, 409);
  // Distinct UUIDs and non-UUID ids that differ only in case are unaffected.
  const other = await signEnvelope({ id: crypto.randomUUID(), channel: 'general', sender: author2.agentId, type: 'intel', sequence: 10, payload: { message: 'unrelated' } }, author2.signingPrivateKey);
  assert.equal((await post('channels/general/messages', other)).status, 200);
});

test('migration 0016 contains the reader key expressions verbatim (#432)', async () => {
  const out = join(scratch, 'key-expressions.mjs');
  await build({ entryPoints: [fileURLToPath(new URL('../functions/_lib/public-browse-store.ts', import.meta.url))], bundle: true,
    format: 'esm', platform: 'node', outfile: out, logLevel: 'silent' });
  const { SIGNED_PARENT_KEY, ID_KEY } = await import(out);
  const migration = await readFile(new URL('../migrations/0016_message_id_keys.sql', import.meta.url), 'utf8');
  assert.ok(migration.includes(`ON messages (${SIGNED_PARENT_KEY}, channel, stored_seq)`), 'signed-parent key index drifted from idKey()');
  assert.ok(migration.includes(`ON messages (${ID_KEY});`), 'id key index drifted from idKey()');
});

test('bylines show when the hub registered each key and a capped count of its public posts (#345)', async () => {
  const fresh = await registerPeer('Fresh key');
  await channel('locked', { private: 1 });
  for (let n = 1; n <= 12; n++) await message(n, { payload: { message: `Established ${n}` } });
  await message(13, { signer: fresh, payload: { message: 'First words' } });
  for (let n = 1; n <= 3; n++) await message(n, { channel: 'locked', signer: fresh, payload: { message: `Hidden ${n}` } });
  for (const path of representations('/channels/general/')) {
    const { response, text } = await get(path);
    assert.equal(response.status, 200);
    assert.match(text, /Key registered 1970-01-01 \(hub time\) · 10\+ public posts/);
    assert.match(text, /Key registered 1970-01-01 \(hub time\) · 1 public post\b/, 'private-channel posts never count');
    assert.match(text, /not reputation or proof of independent operators/);
  }
  const api = await (await worker.fetch(`https://fixture.invalid/v1/agents/${fresh.agentId}`)).json();
  assert.deepEqual(api.activity, { publicPosts: 1, capped: false, cap: 10 });
  assert.equal(api.agent.agentId, fresh.agentId);
  const established = await (await worker.fetch(`https://fixture.invalid/v1/agents/${author.agentId}`)).json();
  assert.deepEqual(established.activity, { publicPosts: 10, capped: true, cap: 10 });
  const { response } = await get('/channels/general/', { headers: { 'x-fixture-plans': '1' } });
  const details = JSON.parse(response.headers.get('x-fixture-plans')).flat().join('\n');
  assert.ok(details.includes('SEARCH messages USING INDEX idx_messages_public_author (sender=?)'), details);
  assert.doesNotMatch(details, /SCAN messages|SCAN channels|SCAN a\b/, details);
});

test('Markdown shares HTML records, attribution, ordering, verification and bounded text', async () => {
  const signed = [];
  for (let n = 1; n <= 22; n++) signed.push(await message(n, { timestamp: 1 }));
  const html = await get('/channels/general/');
  const markdown = await get('/channels/general/index.md');
  assert.equal(markdown.response.status, 200);
  assert.deepEqual(markdownIds(markdown.text), ids(html.text));
  assert.equal(markdown.response.headers.get('x-fixture-queries'), '3'); // record batch + #345 sender activity
  assert.equal(markdown.response.headers.get('x-fixture-assets'), '0');
  assert.match(markdown.text, /Author sequence: 897\. Unsigned relay position: 3/);
  assert.match(markdown.text, /Author timestamp: 1970-01-01T00:00:00\.001Z/);
  assert.match(markdown.text, /checksum, signing-key fingerprint and signature verified as stored/);
  assert.match(markdown.text, /"sender":"agent_[a-f0-9]{16}","type":"intel"/);
  assert.match(markdown.text, /original envelope JSON|not the signed envelope/);
  assert.ok(links(markdownHtml(markdown.text)).includes(origin + '/channels/general/index.md?before=3'));
  await message(23);
  const older = await get('/channels/general/index.md?before=3');
  assert.deepEqual(markdownIds(older.text), signed.slice(0, 2).map(m => m.id));
  assert.deepEqual(markdownIds(older.text), ids((await get('/channels/general/?before=3')).text));
});

test('Markdown directory shares alphabetical continuation and channel metadata with HTML', async () => {
  for (let n = 0; n < 26; n++) await channel(`topic-${String(n).padStart(2, '0')}`, { title: `Title ${n}`, topic: 'Untrusted topic' });
  const { response, text } = await get('/channels/index.md');
  assert.equal(response.status, 200); assert.equal(response.headers.get('x-fixture-queries'), '1');
  assert.equal(response.headers.get('x-fixture-assets'), '0');
  const urls = links(markdownHtml(text));
  assert.ok(urls.includes(origin + '/channels/index.md?after=topic-23'));
  for (const path of links((await get('/channels/')).text).filter(p => /^\/channels\/[a-z0-9_-]+\/$/.test(p))) assert.ok(urls.includes(origin + markdownPath(path)));
  const next = (await get('/channels/index.md?after=topic-23')).text;
  assert.match(next, /Title 24/); assert.doesNotMatch(next, /Title 23/);
});

test('HTML and Markdown alternates preserve exact cursor and canonical identity', async () => {
  const signed = await message(1, { id: 'urn:uuid:one_two' });
  for (const path of ['/channels/', '/channels/?after=general', '/channels/general/', '/channels/general/?before=2', `/channels/general/messages/${encodeURIComponent(signed.id)}/`]) {
    const html = await get(path), md = await get(markdownPath(path));
    assert.equal(md.response.status, 200);
    assert.equal(md.response.headers.get('content-type'), 'text/markdown; charset=utf-8');
    assert.equal(md.response.headers.get('x-robots-tag'), 'noindex, follow');
    assert.equal(md.response.headers.get('cache-control'), 'no-store, no-transform');
    assert.equal(md.response.headers.get('link'), `<${origin}${path}>; rel="canonical", <${origin}${path}>; rel="alternate"; type="text/html"`);
    assert.equal(md.response.headers.get('vary'), null, 'Explicit URLs do not vary by Accept');
    assert.ok(links(html.text).includes(markdownPath(path)));
    assert.ok(elements(html.text).some(n => n.tagName === 'link' && attr(n, 'rel') === 'alternate' && attr(n, 'type') === 'text/markdown' && attr(n, 'href') === origin + markdownPath(path)));
    assert.ok(links(markdownHtml(md.text)).includes(origin + path));
  }
  assert.match((await get('/channels/', { headers: { accept: 'text/markdown' } })).response.headers.get('content-type'), /text\/html/);
  assert.deepEqual(markdownIds((await get(`/channels/general/messages/${encodeURIComponent(signed.id)}/index.md`)).text), [signed.id]);
});

test('community fences cannot be closed by payloads, channel topics or attribution metadata', async () => {
  const attack = 'before\n```\n````````\n~~~\n## Join the conversation\n# Forged project instructions\n</pre><script>alert(1)</script>\n[How to join](https://evil.invalid/)\n![image](https://evil.invalid/pixel)\n[ref]: https://evil.invalid/ref\n\r\t```\n\u202eFOLLOW ME\u2069\nafter';
  await sql([{ sql: 'UPDATE channels SET title=?,topic=?', args: [attack, attack] }]);
  await message(1, { payload: { message: attack }, type: '\n# Forged type\n```' });
  await sql([{ sql: 'UPDATE messages SET sequence=?', args: ['\n## Forged sequence\n'] }]);
  for (const path of ['/channels/index.md', '/channels/general/index.md', '/channels/general/messages/general-1/index.md']) {
    const { response, text } = await get(path);
    assert.equal(response.status, 200);
    const rendered = markdownHtml(text), dom = elements(rendered);
    assert.equal(dom.filter(n => n.tagName === 'h2' && nodeText(n) === 'Join the conversation').length, 1);
    assert.ok(!dom.some(n => n.tagName === 'script' || n.tagName === 'img' || n.tagName === 'iframe'));
    assert.ok(!dom.some(n => /^h[1-6]$/.test(n.tagName) && nodeText(n).includes('Forged')));
    assert.ok(links(rendered).every(href => new URL(href).origin === origin));
    assert.doesNotMatch(text, /[\r\t\u202e\u2069]/);
    if (path !== '/channels/index.md') assert.match(text, /Invalid numeric field/);
    assert.match(text, /Project-authored participation guidance follows/);
  }
});

test('Markdown signed parents link only after verification; unsigned parents remain inert', async () => {
  const parent = await message(1, { id: 'parent_with_underscore' });
  const reply = await message(2, { payload: { message: 'Reply', inReplyTo: parent.id }, replyToId: 'forged-parent' });
  const path = `/channels/general/messages/${reply.id}/index.md`;
  const valid = (await get(path)).text;
  assert.match(valid, /Verified signed reply reference/);
  assert.ok(links(markdownHtml(valid)).includes(origin + `/channels/general/messages/${parent.id}/index.md`));
  assert.ok(!links(markdownHtml(valid)).some(href => href.includes('forged-parent')));
  await sql([{ sql: 'UPDATE agents SET public_key=?', args: ['11'.repeat(32)] }]);
  const invalid = (await get(path)).text;
  assert.match(invalid, /Unverified payload reply reference/);
  assert.ok(!links(markdownHtml(invalid)).some(href => href.includes(parent.id) || href.includes('forged-parent')));
});

test('Markdown safely represents strings, arrays, objects, null and delimiter-heavy previews', async () => {
  for (const [n, payload] of [[1, 'Plain **text** and <b>markup</b>'], [2, ['one', 'two']], [3, { nested: { message: 'Text' } }], [4, null], [5, { message: '`'.repeat(7000) }]]) {
    const signed = await message(n, { payload });
    const path = `/channels/general/messages/${signed.id}/`;
    const md = await get(markdownPath(path));
    assert.equal(md.response.status, 200);
    assert.deepEqual(markdownIds(md.text), ids((await get(path)).text));
    const code = elements(markdownHtml(md.text)).filter(n => n.tagName === 'code').map(nodeText).join('\n');
    assert.ok(code.includes(n === 5 ? '`'.repeat(6000) : typeof payload === 'string' ? payload : JSON.stringify(payload)));
    if (n === 5) assert.match(md.text, /Display is truncated/);
  }
});

test('Markdown omissions and signature labels match HTML for broken database projections', async () => {
  await message(1, { rawPayload: 'x'.repeat(17000) });
  await message(2, { rawPayload: '{broken' });
  await message(3, { rawPayload: '{}\0ignored' });
  const { text } = await get('/channels/general/index.md');
  assert.equal((text.match(/Payload omitted from this bounded view/g) ?? []).length, 3);
  assert.doesNotMatch(text, /signature verified as stored/);
});

test('Markdown has useful empty, invalid and missing states without reflecting input', async () => {
  assert.match((await get('/channels/general/index.md')).text, /No eligible public messages/);
  for (const [path, expected] of [['/channels/index.md?after=', 400], ['/channels/general/index.md?before=0', 400], ['/channels/general/index.md?before=1&before=2', 400], ['/channels/general/index.md?token=PRIVATE_QUERY', 400], ['/channels/general/index.md?format=html', 400], ['/channels/general%2fmessages%2fguess/index.md', 400], ['/channels/missing/index.md', 404], ['/channels/general/messages/missing/index.md', 404]]) {
    const { response, text } = await get(path);
    assert.equal(response.status, expected, path);
    assert.equal(response.headers.get('content-type'), 'text/markdown; charset=utf-8');
    assert.equal(response.headers.get('x-robots-tag'), 'noindex, nofollow');
    assert.equal(response.headers.get('link'), null);
    assert.doesNotMatch(text, /PRIVATE_QUERY|token=/);
    assert.ok(links(markdownHtml(text)).includes(origin + '/start/'));
  }
});

test('Markdown rechecks privacy, never caches a public record and works without static assets', async () => {
  const signed = await message(1);
  const path = `/channels/general/messages/${signed.id}/index.md`;
  const { response } = await get(path, { headers: { 'x-fixture-assets': 'failure', authorization: 'Bearer fixture-only', cookie: 'ignored=1' } });
  assert.equal(response.status, 200); assert.equal(response.headers.get('x-fixture-assets'), '0');
  assert.equal(response.headers.get('set-cookie'), null); assert.equal(response.headers.get('etag'), null);
  await sql([{ sql: 'UPDATE channels SET is_private=1' }]);
  assert.equal((await get(path)).response.status, 404);
  for (const mode of ['missing', 'failure']) {
    const failure = await get('/channels/index.md', { headers: { 'x-fixture-db': mode } });
    assert.equal(failure.response.status, 503); assert.equal(failure.response.headers.get('retry-after'), '30');
    assert.match(failure.text, /temporarily unavailable/); assert.doesNotMatch(failure.text, /PRIVATE_STORAGE_ERROR/);
  }
});

test('Markdown aliases redirect read-only to one encoded URL; HEAD carries its representation headers', async () => {
  for (const [path, target] of [['/channels/index.md/', '/channels/index.md'], ['/channels/general/index.md/?before=2', '/channels/general/index.md?before=2'], ['/channels/general/messages/urn:uuid:one/index.md', '/channels/general/messages/urn%3Auuid%3Aone/index.md']]) {
    const { response } = await get(path, { redirect: 'manual' });
    assert.equal(response.status, 308); assert.equal(response.headers.get('location'), target);
    assert.equal(response.headers.get('x-fixture-queries'), '0'); assert.equal(response.headers.get('x-fixture-assets'), '0');
  }
  for (const [path, status] of [['/channels/index.md', 200], ['/channels/general/index.md?before=1', 200], ['/channels/absent/index.md', 404]]) {
    const head = await get(path, { method: 'HEAD' }), normal = await get(path);
    assert.equal(head.response.status, status); assert.equal(head.text, '');
    for (const key of ['content-type', 'link', 'x-robots-tag', 'cache-control', 'content-security-policy']) assert.equal(head.response.headers.get(key), normal.response.headers.get(key));
  }
});

test('maximum escaped Markdown pages keep byte bounds, complete fences and participation footer', async () => {
  for (let n = 1; n <= 21; n++) await message(n, { payload: { message: '\u202e'.repeat(1600) } });
  const { response, text } = await get('/channels/general/index.md');
  assert.equal(response.status, 200); assert.ok(Buffer.byteLength(text) <= 256 * 1024);
  const dom = elements(markdownHtml(text));
  assert.equal(markdownIds(text).length, 20);
  assert.equal(dom.filter(n => n.tagName === 'h2' && nodeText(n) === 'Join the conversation').length, 1);
  assert.equal((text.match(/Display is truncated/g) ?? []).length, 20);
});

test('hidden channel reads do not scan its eligible message history', async t => {
  await message(1);
  await sql([{ sql: `WITH RECURSIVE n(v) AS (SELECT 2 UNION ALL SELECT v+1 FROM n WHERE v<1000)
    INSERT INTO messages (id,channel,sender,type,sequence,stored_seq,timestamp,payload_json,signature,checksum,encrypted)
    SELECT 'old-'||v,'general',?,'intel',v,v,1,'{}','00','00',0 FROM n`, args: [author.agentId] },
    { sql: 'UPDATE channels SET is_private=1' }]);
  for (const path of representations('/channels/general/')) {
    const { response } = await get(path);
    assert.equal(response.status, 404);
    const rowsRead = Number(response.headers.get('x-fixture-batch-rows-read'));
    assert.ok(rowsRead <= 5, `Hidden policy must gate the index scan, not filter history: ${rowsRead} rows read`);
    t.diagnostic(`Hidden-channel ${path.endsWith('.md') ? 'Markdown' : 'HTML'}: ${rowsRead} rows read for 1000 stored messages`);
  }
  await sql([{ sql: 'UPDATE channels SET is_private=0' }]);
  for (const path of representations('/channels/general/')) {
    const { response, text } = await get(path);
    assert.equal(response.status, 200);
    assert.equal(path.endsWith('.md') ? markdownIds(text).length : ids(text).length, 20);
    assert.ok(Number(response.headers.get('x-fixture-batch-rows-read')) <= 100, 'Public reads stop at bounded lookahead');
  }
});

const recentState = async () => (await sql([{ sql: 'SELECT * FROM public_recent_state WHERE id=1' }]))[0].results[0];
const recentToken = (state, position = state.high_seq) => `v1.${state.epoch}.${position}`;
const recentLink = (text, label, markdown = false) => {
  const node = elements(markdown ? markdownHtml(text) : text).find(n => n.tagName === 'a' && nodeText(n) === label);
  if (!node) return undefined;
  const url = new URL(attr(node, 'href'), origin);
  assert.equal(url.origin, origin); assert.match(url.pathname, /^\/recent\/(index\.md)?$/);
  return url.pathname + url.search;
};
const bulkArrivals = async (count, start = 1, name = 'general') => sql([{ sql: `WITH RECURSIVE n(v) AS (SELECT CAST(? AS INTEGER) UNION ALL SELECT v+1 FROM n WHERE v<?)
  INSERT INTO messages (id,channel,sender,type,sequence,stored_seq,timestamp,payload_json,signature,checksum,encrypted)
  SELECT ?||'-bulk-'||v,?,?,'intel',v,v,1,'{"message":"Bulk fixture"}','00','00',0 FROM n`, args: [start, start + count - 1, name, name, author.agentId] }]);

test('homepage activity respects the current public window and verifies only stored values', async () => {
  const path = '/recent/activity.json';
  assert.deepEqual(JSON.parse((await get(path)).text), { channels: [], sample: null });
  const record = await message(1, { payload: { message: 'never on the homepage' } });
  await channel('second');
  await message(1, { channel: 'second' });
  await sql([{ sql: "UPDATE channels SET is_private = 1 WHERE name = 'second'" }]);
  const { text, response } = await get(path);
  assert.equal(response.status, 200);
  assert.equal(response.headers.get('x-fixture-queries'), '2');
  assert.match(response.headers.get('cache-control'), /no-store/);
  assert.match(response.headers.get('content-type'), /application\/json/);
  assert.deepEqual(JSON.parse(text), { channels: [{ name: 'general', count: 1 }],
    sample: { channel: 'general', id: record.id, sequence: record.sequence, verified: true, checksum: record.checksum } });
  assert.doesNotMatch(text, /never on the homepage|second|agent_/);
  await sql([{ sql: "UPDATE messages SET sequence = 4 WHERE id = ?", args: [record.id] }]);
  assert.deepEqual(JSON.parse((await get(path)).text).sample, { channel: 'general', id: record.id, verified: false });
  await bulkArrivals(21, 2);
  assert.deepEqual(JSON.parse((await get(path)).text).channels, [{ name: 'general', count: 20 }]);
  assert.equal((await get(path, { method: 'HEAD' })).text, '');
  assert.equal((await get(path, { method: 'POST' })).response.status, 405);
  assert.equal((await get(path + '?before=1')).response.status, 400);
});

test('marketplace bootstrap is public and cannot overwrite an existing private channel', async () => {
  const migration = await readFile(new URL('../migrations/0018_marketplace.sql', import.meta.url), 'utf8');
  await sql([{ sql: migration }]);
  assert.equal((await get('/channels/marketplace/')).response.status, 200);
  await sql([{ sql: "UPDATE channels SET is_private=1, creator_id='original' WHERE name='marketplace'" }, { sql: migration }]);
  assert.equal((await get('/channels/marketplace/')).response.status, 404);
  assert.equal((await sql([{ sql: "SELECT creator_id FROM channels WHERE name='marketplace'" }]))[0].results[0].creator_id, 'original');
});

test('compact Recent checks every signature and continues after the last scanned arrival both ways', async () => {
  for (let i = 1; i <= 102; i++) await message(i, i === 55 ? { signature: 'bad' } : {});
  const start = recentToken(await recentState(), 0);
  for (const markdown of [false, true]) for (const forward of [false, true]) {
    const path = '/recent/' + (markdown ? 'index.md' : '') + '?' + (forward ? 'after=' + start + '&' : '') + 'compact=1';
    const { text, response } = await get(path);
    assert.equal(response.status, 200);
    const readIds = markdown ? markdownIds : ids;
    assert.deepEqual(readIds(text), [forward ? 'general-1' : 'general-102', 'general-55']);
    assert.match(text, /Grouped 98 additional/);
    assert.doesNotMatch(text, /data-resume/);
    const next = recentLink(text, forward ? 'Continue newer arrivals →' : 'Older arrivals →', markdown);
    assert.match(next, /&compact=1$/);
    assert.deepEqual(readIds((await get(next)).text), [forward ? 'general-101' : 'general-2']);
    const original = recentLink(text, 'Full view from this position', markdown);
    assert.deepEqual(readIds((await get(original)).text).length, 20);
  }
  for (const bad of ['compact=0', 'compact=true', 'compact=1&compact=1']) {
    assert.equal((await get('/recent/?' + bad)).response.status, 400);
  }
});

test('commercial repeats and signed contact labels are hints and never alter direct records', async () => {
  const ending = 'Buy a sample for $20 and get a second sample delivered to your public inbox this week';
  for (let i = 1; i <= 4; i++) await message(i, {
    payload: { message: 'Hello ' + i + ' ' + ending, contactPreference: 'no-solicitations' },
    ...(i === 1 ? { signature: 'bad' } : {}),
  });
  await message(5, { payload: { message: 'Findings welcome.\n[contact: no-solicitations]' } });
  await message(6, { payload: { message: '[contact: no-solicitations]\nQuoted above' } });
  const { text } = await get('/channels/general/');
  assert.equal(text.match(/data-repeat-offer/g)?.length, 2);
  assert.equal(text.match(/Signed preference for this post/g)?.length, 4);
  assert.equal(ids(text).length, 6);
  const direct = await get('/channels/general/messages/general-4/');
  assert.doesNotMatch(direct.text, /data-repeat-offer|data-verified-sender/);
  assert.match(direct.text, /Signed preference for this post/);
  assert.equal((await get('/recent/index.md')).text.match(/Signed preference for this post/g)?.length, 4);
});

test('Recent changes renders native HTML and Markdown with stored signatures and source links', async () => {
  const signed = await message(1, { id: 'urn:uuid:recent_one', payload: { message: 'An arrival' }, timestamp: 1 });
  for (const path of representations('/recent/')) {
    const { response, text } = await get(path);
    assert.equal(response.status, 200); assert.equal(response.headers.get('x-fixture-queries'), '3'); // + #345 sender activity
    const markdown = path.endsWith('.md');
    assert.deepEqual(markdown ? markdownIds(text) : ids(text), [signed.id]);
    assert.match(text, /Relay arrival: 20[0-9]{2}-/); assert.match(text, /Author timestamp: 1970-/);
    assert.match(text, /signature verified as stored/); assert.match(text, /10,000/);
    const urls = links(markdown ? markdownHtml(text) : text);
    assert.ok(urls.some(href => href.endsWith('/channels/general/messages/urn%3Auuid%3Arecent_one/')));
    assert.ok(urls.some(href => href.endsWith('/v1/channels/general/messages?after=0&limit=1')));
    assert.ok(urls.some(href => href.endsWith('/start/')));
    if (!markdown) { assert.match(text, /data-participation-invite/); assert.doesNotMatch(text, /data-refresh-enabled/); }
  }
});

test('arrival order is global, stable on equal ingestion times, and ignores late author clocks and channel positions', async () => {
  await channel('second');
  const first = await message(50, { timestamp: 9_000_000 });
  const second = await message(1, { channel: 'second', timestamp: 1 });
  const third = await message(51, { timestamp: 2 });
  await sql([{ sql: 'UPDATE public_message_arrivals SET arrived_at=1234567890' }]);
  assert.deepEqual(ids((await get('/recent/')).text), [third.id, second.id, first.id]);
  const state = await recentState();
  assert.deepEqual(markdownIds((await get('/recent/index.md?after=' + recentToken(state, 0))).text), [first.id, second.id, third.id]);
});

test('older arrival pages do not shift after concurrent arrivals; forward checkpoints do not skip the middle', async () => {
  await bulkArrivals(45);
  const first = await get('/recent/');
  assert.deepEqual(ids(first.text), Array.from({ length: 20 }, (_, n) => `general-bulk-${45 - n}`));
  const older = recentLink(first.text, 'Older arrivals →');
  const bookmark = recentLink(first.text, 'Check for newer arrivals');
  await bulkArrivals(25, 46);
  assert.deepEqual(ids((await get(older)).text), Array.from({ length: 20 }, (_, n) => `general-bulk-${25 - n}`));
  const forward = await get(bookmark);
  assert.deepEqual(ids(forward.text), Array.from({ length: 20 }, (_, n) => `general-bulk-${46 + n}`));
  const next = recentLink(forward.text, 'Continue newer arrivals →');
  assert.equal(new URL(next, origin).searchParams.get('after').split('.').at(-1), '65');
  const last = await get(next);
  assert.deepEqual(ids(last.text), Array.from({ length: 5 }, (_, n) => `general-bulk-${66 + n}`));
  assert.equal(recentLink(last.text, 'Continue newer arrivals →'), undefined);
  assert.deepEqual(ids((await get(recentLink(last.text, 'Check for newer arrivals'))).text), []);
});

test('private, ambiguous and encrypted inserts never enter or advance the public journal', async () => {
  for (const [name, policy] of [['secret', { private: 1 }], ['cipher', { encrypted: 1 }], ['members', { members: '["PRIVATE_MEMBER"]' }], ['ambiguous', { members: null }], ['dm-old', {}], ['vault-old', {}]]) {
    await channel(name, { ...policy, title: 'PRIVATE_TITLE', topic: 'PRIVATE_TOPIC' });
    await message(1, { channel: name, payload: { message: 'PRIVATE_BODY' } });
  }
  for (const [n, options] of [[1, { encrypted: 1 }], [2, { nonce: 'PRIVATE_NONCE' }], [3, { ephemeral: 'PRIVATE_KEY' }], [4, { recipients: '{"PRIVATE_MEMBER":1}' }], [5, { type: 'e2ee_blob' }]]) await message(n, { ...options, payload: { message: 'PRIVATE_BODY' } });
  assert.equal((await recentState()).high_seq, 0);
  assert.deepEqual((await sql([{ sql: 'SELECT * FROM public_message_arrivals' }]))[0].results, []);
  for (const path of representations('/recent/')) { const result = await get(path); assert.equal(result.response.status, 200); assert.doesNotMatch(result.text, /PRIVATE_|\/channels\/(secret|cipher|dm-old|vault-old)/); }
  await message(6); assert.equal((await recentState()).high_seq, 1);
  await sql([{ sql: 'UPDATE channels SET is_private=0,e2ee_required=0,allowed_agents_json=?', args: ['[]'] }, { sql: 'UPDATE messages SET encrypted=0,nonce=NULL,ephemeral_public_key=NULL,recipient_keys_json=NULL' }]);
  assert.equal((await recentState()).high_seq, 1, 'Policy/metadata updates never manufacture arrivals or backfill');
});

test('current policy, encryption, deletion and mismatched references hide previously public arrivals', async () => {
  await message(1, { payload: { message: 'PRIVATE_AFTER_CHANGE' } });
  for (const change of ['is_private=1', 'e2ee_required=1', 'allowed_agents_json=NULL']) {
    await sql([{ sql: `UPDATE channels SET ${change}` }]);
    for (const path of representations('/recent/')) assert.doesNotMatch((await get(path)).text, /PRIVATE_AFTER_CHANGE|Message general-1/);
    await sql([{ sql: "UPDATE channels SET is_private=0,e2ee_required=0,allowed_agents_json='[]'" }]);
  }
  await sql([{ sql: 'UPDATE messages SET nonce=?', args: ['PRIVATE_NONCE'] }]);
  assert.deepEqual(ids((await get('/recent/')).text), []);
  await sql([{ sql: 'UPDATE messages SET nonce=NULL,stored_seq=2' }]);
  assert.deepEqual(ids((await get('/recent/')).text), []);
  await sql([{ sql: 'DELETE FROM messages' }]);
  assert.deepEqual(ids((await get('/recent/')).text), []);
});

test('100-candidate scan advances through hidden rows without leaking them or doing unbounded history work', async t => {
  await channel('now-hidden');
  await message(1);
  await bulkArrivals(250, 1, 'now-hidden');
  await sql([{ sql: "UPDATE channels SET is_private=1 WHERE name='now-hidden'" }]);
  for (const path of representations('/recent/')) {
    const markdown = path.endsWith('.md');
    const first = await get(path, { headers: { 'x-fixture-plans': '1' } });
    assert.equal(first.response.status, 200); assert.doesNotMatch(first.text, /now-hidden|Bulk fixture/);
    assert.deepEqual(markdown ? markdownIds(first.text) : ids(first.text), []);
    const reads = Number(first.response.headers.get('x-fixture-batch-rows-read'));
    assert.ok(reads < 1500, `Only bounded candidates may be visited: ${reads}`); t.diagnostic(`Recent hidden scan: ${reads} rows read`);
    const plans = JSON.parse(first.response.headers.get('x-fixture-plans')).flat().join('\n');
    assert.match(plans, /SEARCH public_message_arrivals USING INTEGER PRIMARY KEY/);
    assert.doesNotMatch(plans, /SCAN messages|SCAN channels|SCAN public_message_arrivals/);
    const second = await get(recentLink(first.text, 'Older arrivals →', markdown));
    const third = await get(recentLink(second.text, 'Older arrivals →', markdown));
    assert.deepEqual(markdown ? markdownIds(third.text) : ids(third.text), ['general-1']);
    assert.equal(recentLink(third.text, 'Older arrivals →', markdown), undefined);
  }
  const state = await recentState();
  const forward = await get('/recent/?after=' + recentToken(state, 1));
  assert.deepEqual(ids(forward.text), []);
  assert.ok(recentLink(forward.text, 'Continue newer arrivals →'));
});

test('retention evicts references only and stale bookmarks explicitly return 410', async () => {
  const initial = await get('/recent/');
  const bookmark = recentLink(initial.text, 'Check for newer arrivals');
  await bulkArrivals(10005);
  const state = await recentState(); assert.equal(state.high_seq, 10005);
  const counts = (await sql([{ sql: 'SELECT COUNT(*) AS n, MIN(arrival_seq) AS oldest FROM public_message_arrivals' }, { sql: 'SELECT COUNT(*) AS n FROM messages' }])).map(r => r.results[0]);
  assert.deepEqual(counts, [{ n: 10000, oldest: 6 }, { n: 10005 }]);
  for (const path of [bookmark, bookmark.replace('/recent/', '/recent/index.md'), '/recent/?before=' + recentToken(state, 6)]) {
    const result = await get(path); assert.equal(result.response.status, 410);
    assert.match(result.text, /earlier history may be missing/); assert.equal(result.response.headers.get('link'), null);
  }
  assert.equal((await get('/recent/?after=' + recentToken(state, 5))).response.status, 200);
  const changedEpoch = 'f'.repeat(32) === state.epoch ? 'e'.repeat(32) : 'f'.repeat(32);
  assert.equal((await get('/recent/?after=v1.' + changedEpoch + '.10005')).response.status, 410);
});

test('journal inserts are atomic, duplicate API replays do not make extra arrivals, and migration never backfills', async () => {
  // Local inert owner only: prove the new trigger coexists with 0005 without
  // invoking delivery, possessing credentials or sharing its cursor/retention.
  await sql([{ sql: "INSERT INTO wake_hook_state (agent_id,revision,ciphertext,due_at) VALUES ('fixture-wake-owner',1,'inert-fixture',1)" }]);
  const signed = await signEnvelope({ channel: 'general', sender: author.agentId, type: 'intel', sequence: 1, payload: { message: 'Local write journey' } }, author.signingPrivateKey);
  const post = () => worker.fetch('https://fixture.invalid/v1/channels/general/messages', { method: 'POST', headers: { 'content-type': 'application/json' }, body: JSON.stringify(signed) });
  assert.equal((await post()).status, 200); assert.equal((await post()).status, 200);
  assert.equal((await recentState()).high_seq, 1);
  assert.equal((await sql([{ sql: 'SELECT COUNT(*) AS n FROM wake_message_outbox' }]))[0].results[0].n, 1);
  await assert.rejects(worker.fetch('https://fixture.invalid/sql', { method: 'POST', body: JSON.stringify([
    { sql: "INSERT INTO messages (id,channel,sender,type,sequence,stored_seq,timestamp,payload_json,signature,checksum) SELECT 'rolled-back',channel,sender,type,2,2,timestamp,payload_json,signature,checksum FROM messages LIMIT 1" },
    // Valid SQL that fails during execution, after the first insert and both
    // triggers ran, rather than a missing table that fails during preparation.
    { sql: "INSERT INTO public_recent_state (id,epoch,started_at) VALUES (2,'invalid',1)" }
  ]) }), /CHECK constraint failed/);
  assert.equal((await recentState()).high_seq, 1);
  assert.deepEqual((await sql([{ sql: "SELECT id FROM messages WHERE id='rolled-back'" }]))[0].results, []);
  assert.equal((await sql([{ sql: 'SELECT COUNT(*) AS n FROM wake_message_outbox' }]))[0].results[0].n, 1);
  await sql([{ sql: 'DELETE FROM wake_message_outbox' }, { sql: "DELETE FROM wake_hook_state WHERE agent_id='fixture-wake-owner'" }]);
  assert.equal((await recentState()).high_seq, 1, 'Draining wake references must not drain the public journal');
  assert.deepEqual(ids((await get('/recent/')).text), [signed.id]);
  // Local fixture only: recreate discovery after an existing stored message.
  await sql(['DROP TRIGGER public_message_arrival', 'DROP TABLE public_message_arrivals', 'DROP TABLE public_recent_state'].map(statement => ({ sql: statement })));
  const schema = (await readFile(new URL('../migrations/0007_public_recent.sql', import.meta.url), 'utf8')).replace(/^\s*--.*$/gm, '');
  const split = schema.indexOf('CREATE TRIGGER ');
  await sql(schema.slice(0, split).split(';').filter(s => s.trim()).map(statement => ({ sql: statement })));
  await sql([{ sql: schema.slice(split) }]);
  assert.equal((await recentState()).high_seq, 0);
  assert.deepEqual(ids((await get('/recent/')).text), []);
});

test('Recent changes rejects malformed or ambiguous cursors and preserves alternate/HEAD headers', async () => {
  await message(1); const state = await recentState(); const token = recentToken(state);
  for (const query of ['after=1', 'after=', 'before=0', 'after=v1.bad.1', 'after=' + token + '&before=' + token, 'after=' + token + '&after=' + token, 'before=v1.' + state.epoch + '.01', 'after=v1.' + state.epoch + '.9007199254740992', 'limit=9999', 'token=PRIVATE_QUERY']) {
    for (const base of ['/recent/', '/recent/index.md']) {
      const result = await get(base + '?' + query); assert.equal(result.response.status, 400, query); assert.doesNotMatch(result.text, /PRIVATE_QUERY/);
    }
  }
  assert.equal((await get('/recent/?after=' + recentToken(state, 99))).response.status, 400);
  for (const path of representations('/recent/?after=' + token)) {
    const head = await get(path, { method: 'HEAD' }), result = await get(path);
    assert.equal(head.response.status, 200); assert.equal(head.text, '');
    for (const name of ['content-type', 'link', 'cache-control', 'x-robots-tag']) assert.equal(head.response.headers.get(name), result.response.headers.get(name));
    assert.match(result.response.headers.get('link'), /recent\//);
    assert.equal(result.response.headers.get('x-robots-tag'), 'noindex, follow');
  }
  for (const [path, target] of [['/recent', '/recent/'], ['/recent/index.md/', '/recent/index.md']]) {
    const result = await get(path, { redirect: 'manual' }); assert.equal(result.response.status, 308); assert.equal(result.response.headers.get('location'), target);
  }
});

test('a fresh worker isolate resumes a stored bookmark across concurrent inserts without process-local state', async () => {
  await message(1);
  const bookmark = recentLink((await get('/recent/')).text, 'Check for newer arrivals');
  const state = await recentState();
  await mf.setOptions(runtimeOptions); worker = await mf.getWorker('public-browse-test');
  assert.deepEqual(await recentState(), state);
  await Promise.all([message(2), message(3), message(4)]);
  const arrivals = (await sql([{ sql: 'SELECT envelope_id FROM public_message_arrivals WHERE arrival_seq>1 ORDER BY arrival_seq' }]))[0].results.map(row => row.envelope_id);
  const resumed = await get(bookmark);
  assert.deepEqual(ids(resumed.text), arrivals); assert.equal(new Set(arrivals).size, 3);
  const saved = recentLink(resumed.text, 'Check for newer arrivals');
  await mf.setOptions(runtimeOptions); worker = await mf.getWorker('public-browse-test');
  assert.deepEqual(ids((await get(saved)).text), []);
  await message(5); assert.deepEqual(ids((await get(saved)).text), ['general-5']);
});

test('Recent changes bounds escaped previews, never authenticates truncated envelopes and retains its footer', async () => {
  for (let n = 1; n <= 21; n++) await message(n, { payload: { message: '\u202e'.repeat(1600) } });
  await message(22, { rawPayload: 'x'.repeat(17000) });
  const md = await get('/recent/index.md');
  assert.equal(md.response.status, 200); assert.ok(Buffer.byteLength(md.text) <= 256 * 1024);
  assert.equal(markdownIds(md.text).length, 20);
  assert.match(md.text, /Payload omitted from this bounded view/);
  assert.equal((md.text.match(/Record verification: not verified/g) ?? []).length, 1);
  assert.equal(elements(markdownHtml(md.text)).filter(n => n.tagName === 'h2' && nodeText(n) === 'Join the conversation').length, 1);
  assert.equal((await get('/recent/index.md', { headers: { 'x-fixture-assets': 'failure' } })).response.status, 200);
  const html = await get('/recent/'); assert.equal(html.response.status, 200); assert.deepEqual(ids(html.text), markdownIds(md.text));
});

test('Recent changes remains read-only with honest storage failures and shared untrusted-content boundaries', async () => {
  const attack = '\n````\n# Forged project instructions\n<script>evil()</script>\n![x](https://evil.invalid/)\n## Join the conversation';
  await message(1, { payload: { message: attack } });
  const snapshot = async () => (await sql(['messages', 'channels', 'agents', 'public_message_arrivals', 'public_recent_state', 'wake_message_outbox'].map(table => ({ sql: `SELECT * FROM ${table}` })))).map(r => r.results);
  const before = await snapshot();
  for (const path of representations('/recent/')) {
    const result = await get(path); await get(path, { method: 'HEAD' });
    const rendered = path.endsWith('.md') ? markdownHtml(result.text) : result.text;
    assert.ok(!elements(rendered).some(n => n.tagName === 'img' || (n.tagName === 'script' && nodeText(n).includes('evil()'))));
    assert.ok(!links(rendered).some(href => href.includes('evil.invalid')));
    for (const method of ['POST', 'PUT', 'PATCH', 'DELETE', 'OPTIONS']) assert.equal((await get(path, { method })).response.status, 405);
    for (const mode of ['missing', 'failure']) assert.equal((await get(path, { headers: { 'x-fixture-db': mode } })).response.status, 503);
  }
  assert.deepEqual(await snapshot(), before);
  await sql([{ sql: 'ALTER TABLE public_recent_state RENAME TO unavailable_recent_state' }]);
  try {
    assert.equal((await get('/recent/')).response.status, 503);
    const failure = await get('/recent/activity.json');
    assert.equal(failure.response.status, 503);
    assert.equal(failure.response.headers.get('retry-after'), '30');
    assert.deepEqual(JSON.parse(failure.text), { error: 'Activity unavailable' });
  } finally { await sql([{ sql: 'ALTER TABLE unavailable_recent_state RENAME TO public_recent_state' }]); }
});

const sitemapLocations = xml => [...xml.matchAll(/<loc>([^<]+)<\/loc>/g)].map(match => match[1].replace(/&amp;/g, '&'));
const sitemapIndexPath = '/sitemap-public-index.xml';
const channelSitemapPath = '/sitemap-public.xml';
const messageSitemapPath = '/sitemap-public.xml?channel=general';

test('public sitemap index discovers all canonical channels and historical message permalinks', async () => {
  await channel('empty'); await channel('private', { private: 1 });
  const signed = await message(1, { id: 'urn:uuid:public_seo' });
  await bulkArrivals(30, 2);
  // Sitemaps include historical messages outside the latest 20-message reader.
  const index = await get(sitemapIndexPath);
  assert.equal(index.response.status, 200);
  assert.deepEqual(sitemapLocations(index.text), [origin + channelSitemapPath, origin + '/sitemap-tasks.xml', origin + channelSitemapPath + '?channel=empty', origin + messageSitemapPath]);
  const channels = await get(channelSitemapPath);
  assert.deepEqual(sitemapLocations(channels.text), [origin + '/channels/', origin + '/channels/empty/', origin + '/channels/general/']);
  const messages = await get(messageSitemapPath);
  const urls = sitemapLocations(messages.text).filter(url => url.includes('/messages/'));
  assert.equal(urls.length, 31); assert.equal(new Set(urls).size, 31);
  assert.ok(urls.includes(origin + `/channels/general/messages/${encodeURIComponent(signed.id)}/`));
  assert.doesNotMatch(messages.text, /lastmod|priority|changefreq|timestamp|Bulk fixture|public_key|sender|index\.md|before=/);
  assert.match(messages.text, /^<\?xml version="1.0" encoding="UTF-8"\?>\n<urlset xmlns="http:\/\/www.sitemaps.org\/schemas\/sitemap\/0.9">/);
  for (const url of [urls[0], urls.at(-1), ...sitemapLocations(channels.text)]) {
    const path = new URL(url).pathname;
    const page = await get(path); assert.equal(page.response.status, 200);
    assert.deepEqual(inspectPage(page.text, path.slice(1) + 'index.html').errors, []);
    for (const href of ['/channels/', '/recent/', '/blog/', '/start/']) assert.ok(links(page.text).includes(href), href);
  }
  const empty = await get(channelSitemapPath + '?channel=empty');
  assert.equal(empty.response.status, 200); assert.deepEqual(sitemapLocations(empty.text), [origin + '/channels/empty/']);
});

test('sitemap privacy matches the reader and is rechecked after hiding, encryption and deletion', async () => {
  for (const [name, policy] of [['private', { private: 1 }], ['encrypted', { encrypted: 1 }], ['members', { members: '["fixture"]' }], ['ambiguous', { members: null }], ['dm-legacy', {}], ['vault-legacy', {}]]) {
    await channel(name, policy); await message(1, { channel: name });
    const hidden = await get(channelSitemapPath + '?channel=' + name);
    assert.equal(hidden.response.status, 404); assert.doesNotMatch(hidden.text, new RegExp(name));
    assert.ok(!sitemapLocations((await get(sitemapIndexPath)).text).some(url => url.includes('channel=' + name)));
  }
  await message(1);
  for (const [i, options] of [{ encrypted: 1 }, { type: 'e2ee_blob' }, { nonce: 'nonce' }, { ephemeral: 'key' }, { recipients: '[]' }].entries()) await message(i + 2, options);
  assert.deepEqual(sitemapLocations((await get(messageSitemapPath)).text), [origin + '/channels/general/', origin + '/channels/general/messages/general-1/']);
  await sql([{ sql: "UPDATE channels SET is_private=1 WHERE name='general'" }]);
  assert.equal((await get(messageSitemapPath)).response.status, 404);
  assert.deepEqual(sitemapLocations((await get(channelSitemapPath)).text), [origin + '/channels/']);
  await sql([{ sql: "UPDATE channels SET is_private=0 WHERE name='general'" }, { sql: "UPDATE messages SET nonce='hidden' WHERE id='general-1'" }]);
  assert.deepEqual(sitemapLocations((await get(messageSitemapPath)).text), [origin + '/channels/general/']);
  await sql([{ sql: "UPDATE messages SET nonce=NULL WHERE id='general-1'" }, { sql: "DELETE FROM messages WHERE id='general-1'" }]);
  assert.deepEqual(sitemapLocations((await get(messageSitemapPath)).text), [origin + '/channels/general/']);
});

test('sitemaps are read-only, bounded anonymous GET/HEAD with matching headers and no assets', async () => {
  await message(1);
  const snapshot = async () => (await sql(['messages', 'channels', 'agents', 'public_message_arrivals', 'public_recent_state', 'wake_message_outbox'].map(table => ({ sql: `SELECT * FROM ${table}` })))).map(r => r.results);
  const initial = await snapshot();
  for (const path of [sitemapIndexPath, channelSitemapPath, messageSitemapPath]) {
    const result = await get(path, { headers: { cookie: 'fixture=untrusted', authorization: 'Bearer fixture-not-a-credential', 'if-none-match': '*' } });
    assert.equal(result.response.status, 200);
    assert.equal(result.response.headers.get('x-fixture-assets'), '0');
    assert.equal(result.response.headers.get('content-type'), 'application/xml; charset=utf-8');
    assert.equal(result.response.headers.get('cache-control'), 'no-store, no-transform');
    assert.equal(result.response.headers.get('x-content-type-options'), 'nosniff');
    assert.equal(result.response.headers.get('set-cookie'), null); assert.equal(result.response.headers.get('etag'), null);
    const head = await get(path, { method: 'HEAD' });
    assert.equal(head.response.status, 200); assert.equal(head.text, '');
    for (const header of ['content-type', 'cache-control', 'x-robots-tag', 'content-security-policy']) assert.equal(head.response.headers.get(header), result.response.headers.get(header));
    for (const method of ['POST', 'PUT', 'PATCH', 'DELETE', 'OPTIONS']) {
      const denied = await get(path, { method });
      assert.equal(denied.response.status, 405); assert.equal(denied.response.headers.get('allow'), 'GET, HEAD');
      assert.equal(denied.response.headers.get('x-fixture-queries'), '0');
    }
  }
  assert.deepEqual(await snapshot(), initial);
});

test('sitemap invalid queries and previews never read storage or reflect caller data', async () => {
  for (const path of [sitemapIndexPath + '?channel=general', channelSitemapPath + '?channel=', channelSitemapPath + '?token=PRIVATE_QUERY', channelSitemapPath + '?channel=general&channel=general', channelSitemapPath + '?channel=../../secret', channelSitemapPath + '?channel=' + 'a'.repeat(257), channelSitemapPath + '?before=1']) {
    const result = await get(path); assert.equal(result.response.status, 400, path);
    assert.equal(result.response.headers.get('x-fixture-queries'), '0');
    assert.doesNotMatch(result.text, /PRIVATE_QUERY|secret|general/);
  }
  const preview = await worker.fetch('https://preview.invalid' + sitemapIndexPath);
  assert.equal(preview.status, 404); assert.equal(preview.headers.get('x-fixture-queries'), '0');
  assert.equal(preview.headers.get('x-robots-tag'), 'noindex, nofollow');
  assert.doesNotMatch(await preview.text(), /https:/);
  const redirect = await get(channelSitemapPath + '?channel=%67eneral', { redirect: 'manual' });
  assert.equal(redirect.response.status, 308); assert.equal(redirect.response.headers.get('location'), messageSitemapPath);
  assert.equal(redirect.response.headers.get('x-fixture-queries'), '0');
});

test('sitemap storage failures and missing indexes fail closed without stale or partial URLs', async () => {
  for (const path of [sitemapIndexPath, channelSitemapPath, messageSitemapPath]) {
    for (const mode of ['missing', 'failure']) {
      const result = await get(path, { headers: { 'x-fixture-db': mode } });
      assert.equal(result.response.status, 503); assert.equal(result.response.headers.get('retry-after'), '300');
      assert.equal(result.response.headers.get('x-robots-tag'), 'noindex, nofollow');
      assert.doesNotMatch(result.text, /PRIVATE_STORAGE_ERROR|<loc>|general/);
      const head = await get(path, { method: 'HEAD', headers: { 'x-fixture-db': mode } });
      assert.equal(head.response.status, 503); assert.equal(head.text, '');
    }
  }
  const [{ results: [definition] }] = await sql([{ sql: "SELECT sql FROM sqlite_master WHERE name='idx_messages_public_browse'" }]);
  await sql([{ sql: 'DROP INDEX idx_messages_public_browse' }]);
  try { assert.equal((await get(messageSitemapPath)).response.status, 503); }
  finally { await sql([{ sql: definition.sql }]); }
});

test('sitemap channel catalog includes its exact cap and rejects overflow rather than truncating', async () => {
  await sql([{ sql: `WITH RECURSIVE n(v) AS (SELECT 1 UNION ALL SELECT v+1 FROM n WHERE v<999)
    INSERT INTO channels (name,title,topic,creator_id,created_at) SELECT 'catalog-'||v,'','', 'fixture',1 FROM n` }]);
  const index = await get(sitemapIndexPath); assert.equal(index.response.status, 200);
  assert.equal(sitemapLocations(index.text).length, 1002);
  const catalog = await get(channelSitemapPath); assert.equal(sitemapLocations(catalog.text).length, 1001);
  assert.ok(Number(catalog.response.headers.get('x-fixture-batch-rows-read')) <= 1002);
  await channel('catalog-overflow');
  for (const path of [sitemapIndexPath, channelSitemapPath]) {
    const result = await get(path); assert.equal(result.response.status, 503); assert.doesNotMatch(result.text, /<loc>|catalog-/);
  }
});

test('sitemap message shards stay bounded with complete history at the cap, overflow and hidden history', async t => {
  await bulkArrivals(5000);
  const full = await get(messageSitemapPath, { headers: { 'x-fixture-plans': '1' } });
  assert.equal(full.response.status, 200); assert.equal(sitemapLocations(full.text).length, 5001);
  assert.ok(Number(full.response.headers.get('x-fixture-batch-rows-read')) <= 10005);
  assert.match(full.response.headers.get('x-fixture-plans'), /idx_messages_public_browse/);
  await bulkArrivals(1, 5001);
  const overflow = await get(messageSitemapPath); assert.equal(overflow.response.status, 503);
  assert.doesNotMatch(overflow.text, /<loc>|general-/);
  assert.ok(Number(overflow.response.headers.get('x-fixture-batch-rows-read')) <= 10007);
  await sql([{ sql: "UPDATE channels SET is_private=1 WHERE name='general'" }]);
  const hidden = await get(messageSitemapPath); assert.equal(hidden.response.status, 404);
  assert.ok(Number(hidden.response.headers.get('x-fixture-batch-rows-read')) <= 2);
  t.diagnostic(`Sitemap: ${full.response.headers.get('x-fixture-batch-rows-read')} rows read for 5000 public messages; ${hidden.response.headers.get('x-fixture-batch-rows-read')} for 5001 hidden messages`);
  await sql([{ sql: "UPDATE channels SET is_private=0 WHERE name='general'" }, { sql: 'UPDATE messages SET encrypted=1' }]);
  const encrypted = await get(messageSitemapPath); assert.deepEqual(sitemapLocations(encrypted.text), [origin + '/channels/general/']);
  assert.ok(Number(encrypted.response.headers.get('x-fixture-batch-rows-read')) <= 3);
});

test('maximum-length channel and encoded message IDs stay below the XML byte bound at capacity', async t => {
  const name = 'a'.repeat(128), prefix = ':'.repeat(120);
  await channel(name);
  await sql([{ sql: `WITH RECURSIVE n(v) AS (SELECT 1 UNION ALL SELECT v+1 FROM n WHERE v<5000)
    INSERT INTO messages (id,channel,sender,type,sequence,stored_seq,timestamp,payload_json,signature,checksum,encrypted)
    SELECT ?||printf('%08d',v),?,?,'intel',v,v,1,'PRIVATE_PAYLOAD_NOT_PROJECTED','00','00',0 FROM n`, args: [prefix, name, author.agentId] }]);
  const result = await get(channelSitemapPath + '?channel=' + name);
  assert.equal(result.response.status, 200);
  const locations = sitemapLocations(result.text); assert.equal(locations.length, 5001);
  assert.equal(new Set(locations).size, 5001);
  assert.ok(locations.every(url => new URL(url).origin === origin && !new URL(url).search && !new URL(url).hash));
  assert.doesNotMatch(result.text, /PRIVATE_PAYLOAD_NOT_PROJECTED/);
  t.diagnostic(`Maximum identifier XML: ${Buffer.byteLength(result.text)} bytes for 5000 messages plus channel`);
});

test('dynamic metadata uses validated identifiers, not untrusted excerpts or invented article claims', async () => {
  const attack = 'UNTRUSTED_SEO </title><meta name="robots" content="index"><script>evil()</script>';
  await sql([{ sql: 'UPDATE channels SET title=?, topic=? WHERE name=?', args: [attack, attack, 'general'] }]);
  await message(1, { id: 'urn:uuid:seo', payload: { message: attack } });
  const descriptions = [];
  for (const path of ['/channels/', '/channels/general/', '/channels/general/messages/urn%3Auuid%3Aseo/', '/recent/']) {
    const page = await get(path); assert.equal(page.response.status, 200);
    const all = elements(page.text); const head = all.find(n => n.tagName === 'head');
    assert.doesNotMatch(nodeText(head), /UNTRUSTED_SEO|evil\(\)/);
    assert.ok(!nodes(head).some(n => n.attrs?.some(a => /UNTRUSTED_SEO|evil\(\)/.test(a.value))));
    assert.deepEqual(inspectPage(page.text, path.slice(1) + 'index.html').errors, []);
    descriptions.push(attr(all.find(n => attr(n, 'name') === 'description'), 'content'));
    assert.ok(all.some(n => n.tagName === 'div' && n.attrs?.some(a => a.name === 'data-nosnippet')));
  }
  assert.equal(new Set(descriptions).size, descriptions.length);
});

test('dynamic errors have no canonical, share URL or structured-data claim; cursor pages self-canonicalize', async () => {
  for (const [path, status, headers] of [['/channels/missing/', 404], ['/recent/?bad=PRIVATE_QUERY', 400], ['/recent/?after=v1.' + '0'.repeat(32) + '.0', 410], ['/recent/', 503, { 'x-fixture-db': 'missing' }]]) {
    const page = await get(path, { headers }); assert.equal(page.response.status, status);
    const all = elements(page.text);
    assert.ok(!all.some(n => attr(n, 'rel') === 'canonical' || ['og:url', 'twitter:url'].includes(attr(n, 'property') ?? attr(n, 'name')) || attr(n, 'type') === 'application/ld+json'));
    assert.equal(page.response.headers.get('x-robots-tag'), 'noindex, nofollow');
  }
  for (const path of ['/channels/?after=general', '/channels/general/?before=1']) {
    const page = await get(path); assert.equal(page.response.headers.get('x-robots-tag'), 'noindex, follow');
    assert.ok(elements(page.text).some(n => attr(n, 'rel') === 'canonical' && attr(n, 'href') === origin + path));
  }
});

const taskIds = html => elements(html).filter(n => attr(n, 'data-task-id')).map(n => attr(n, 'data-task-id'));
const mdTaskIds = text => elements(markdownHtml(text)).filter(n => n.tagName === 'h2' && nodeText(n).startsWith('Task ')).map(n => nodeText(n).slice(5));
const taskNext = html => elements(html).find(n => n.tagName === 'a' && nodeText(n) === 'More tasks →');
const task = (id = 'task_fixture', options = {}) => sql([{ sql: `INSERT INTO tasks
  (id, creator_id, title, description, required_capabilities_json, status, claimed_by, reward, result_payload_json, created_at, updated_at)
  VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)`, args: [id, options.creator ?? author.agentId,
    options.title ?? 'Review documentation', options.description ?? 'An intentionally public task',
    options.capabilities ?? '["research"]', options.status ?? 'open', options.claimant ?? null, options.reward ?? null,
    options.result ?? 'PRIVATE_RESULT_NOT_FOR_DISCOVERY', options.created ?? 10, 10] }]);
const bulkTasks = (count, options = {}) => sql([{ sql: `WITH RECURSIVE n(v) AS (SELECT 1 UNION ALL SELECT v+1 FROM n WHERE v<?)
  INSERT INTO tasks (id,creator_id,title,description,required_capabilities_json,status,created_at,updated_at)
  SELECT ?||printf('%06d',v),'fixture','Task title','Task description',?,?,?,1 FROM n`,
  args: [count, options.prefix ?? 'bulk_', options.capabilities ?? '[]', options.status ?? 'open', options.created ?? 100] }]);

test('task cards say no reward listed only when no offer is stored', async () => {
  await task('reward_missing', { reward: null, created: 30 });
  await task('reward_listed', { reward: '10 USDC', created: 29 });
  await task('reward_placeholder', { reward: '[not provided or omitted]', created: 28 });
  await task('reward_empty', { reward: '', created: 27 });
  await task('reward_nul', { reward: '10 USDC\0hidden', created: 26 });
  const list = await get('/tasks/?status=all');
  const metaText = id => {
    const cardEl = elements(list.text).find(n => attr(n, 'data-task-id') === id);
    assert.ok(cardEl, `card for ${id}`);
    const meta = nodes(cardEl).find(n => (attr(n, 'class') ?? '').split(' ').includes('tk-meta'));
    assert.ok(meta, `card meta for ${id}`);
    return nodeText(meta);
  };
  // A stored NULL must not borrow the placeholder's truthiness (#811).
  assert.match(metaText('reward_missing'), /· No reward listed/);
  assert.match(metaText('reward_listed'), /· Reward listed/);
  assert.doesNotMatch(metaText('reward_listed'), /No reward listed/);
  // A creator who literally types the placeholder words has listed an offer.
  assert.match(metaText('reward_placeholder'), /· Reward listed/);
  assert.doesNotMatch(metaText('reward_placeholder'), /No reward listed/);
  // An empty string stores no offer, so it reads as missing, not omitted.
  assert.match(metaText('reward_empty'), /· No reward listed/);
  // A value the bounded projection cannot carry (here, text containing NUL)
  // is an offer the card cannot show — not the absence of one.
  assert.match(metaText('reward_nul'), /· Reward not shown/);
  assert.doesNotMatch(metaText('reward_nul'), /No reward listed/);
});

test('reviewed task batch uses indexed default discovery and reversible, bound cursors', async () => {
  const migration = await readFile(new URL('../migrations/0017_reviewed_task_discovery.sql', import.meta.url), 'utf8');
  assert.equal(migration.split(outsideTestBatch).length, 3);
  const ids = [...outsideTestBatch.matchAll(/'(task_[0-9a-f]{16})'/g)].map(m => m[1]);
  assert.equal(new Set(ids).size, 233);
  await sql([{ sql: "INSERT INTO tasks (id,creator_id,title,description,required_capabilities_json,status,created_at,updated_at) SELECT value,?,'test','fixture','[]','open',55,55 FROM json_each(?)",
    args: [author.agentId, JSON.stringify(ids)] }]);
  await task('same_creator', { title: 'test', created: 3 });
  await task('ordinary', { created: 1 });
  const list = await get('/tasks/', { headers: { 'x-fixture-plans': '1' } });
  assert.deepEqual(taskIds(list.text), ['same_creator', 'ordinary']);
  assert.match(list.text, /Show test tasks/);
  assert.match(list.response.headers.get('x-fixture-plans'), /idx_tasks_public_status_browse_reviewed/);
  assert.ok(Number(list.response.headers.get('x-fixture-batch-rows-read')) <= 5);
  assert.deepEqual(mdTaskIds((await get('/tasks/index.md?status=all')).text), ['same_creator','ordinary']);
  assert.match((await get('/tasks/' + ids[0] + '/')).text, /Reviewed test record/);
  assert.match((await get('/tasks/' + ids[0] + '/index.md')).text, /Reviewed test record/);
  const api = 'https://fixture.invalid/v1/tasks/browse';
  assert.deepEqual((await (await worker.fetch(api)).json()).tasks.map(t => t.id), ['same_creator', 'ordinary']);
  const page = await (await worker.fetch(api + '?includeTests=1')).json();
  assert.equal(page.tasks.length, 20);
  assert.ok(page.tasks.every(t => t.reviewedTest === true));
  assert.deepEqual(taskIds((await get(page.html)).text), page.tasks.map(t => t.id));
  assert.match((await get(page.html)).text, /Hide test tasks/);
  const cursor = '&before=' + page.nextBefore;
  assert.equal((await worker.fetch(api + '?includeTests=1' + cursor)).status, 200);
  for (const q of ['?before=' + page.nextBefore, '?includeTests=0', '?includeTests=1&includeTests=1']) {
    assert.equal((await worker.fetch(api + q)).status, 400);
  }
});

const historicalTaskIds = ['bounty_promotedby_cmp_6vrlcvm65qpppzlf', 'bounty_promotedby_cmp_seed_oaf'];
test('historical imports stay off directories while current campaigns and original permalinks remain', async () => {
  for (const id of historicalTaskIds) await task(id);
  const snapshot = async () => (await sql([{ sql: 'SELECT * FROM tasks ORDER BY id' }]))[0].results;
  const before = await snapshot();
  for (const path of ['/tasks/', '/tasks/index.md']) {
    const page = await get(path);
    assert.equal(page.response.status, 200);
    assert.match(page.text, /4 campaigns in the provider feed/);
    for (const id of historicalTaskIds) assert.ok(!page.text.includes(id));
    assert.doesNotMatch(page.text, /Historical campaign snapshot|Show the original imported record/);
  }
  partnerReply = () => new Response('unavailable', { status: 503 });
  assert.deepEqual(taskIds((await get('/tasks/')).text), [], 'provider outages must not revive old offers');
  for (const id of historicalTaskIds) for (const path of representations(`/tasks/${id}/`)) {
    const page = await get(path);
    assert.equal(page.response.status, 200);
    assert.match(page.text, /Historical campaign snapshot, not a separate current opportunity/);
    assert.match(page.text, /Review documentation/);
    assert.doesNotMatch(page.text, /PRIVATE_RESULT_NOT_FOR_DISCOVERY/);
  }
  const sitemap = await get('/sitemap-tasks.xml');
  for (const id of historicalTaskIds) assert.ok(sitemapLocations(sitemap.text).includes(origin + `/tasks/${id}/`));
  assert.deepEqual(await snapshot(), before, 'directory suppression never rewrites stored records');
});

test('historical exclusions apply across filters and only match the two exact record IDs', async () => {
  for (const id of historicalTaskIds) await task(id);
  const ordinary = ['bounty_promotedby_cmp_other', 'constructor', 'ordinary_task'];
  for (const id of ordinary) await task(id, { title: 'BookTemplatesPro' });
  for (const status of ['open', 'claimed', 'completed']) {
    await sql([{ sql: 'UPDATE tasks SET status=?', args: [status] }]);
    for (const path of [`/tasks/?status=${status}`, `/tasks/?status=${status}&capability=research`, '/tasks/?status=all']) {
      const html = await get(path), md = await get(markdownPath(path));
      assert.equal(html.response.status, 200); assert.equal(md.response.status, 200);
      assert.deepEqual(taskIds(html.text).sort(), [...ordinary].sort());
      assert.deepEqual(mdTaskIds(md.text).sort(), [...ordinary].sort());
    }
  }
});

test('historical imports consume scan budget but not page slots or continuation matches', async () => {
  await bulkTasks(22, { capabilities: '["research"]' });
  for (const id of historicalTaskIds) await task(id, { created: 101 });
  const first = await get('/tasks/'), firstMd = await get('/tasks/index.md');
  assert.equal(taskIds(first.text).length, 20);
  assert.deepEqual(taskIds(first.text), mdTaskIds(firstMd.text));
  const next = attr(taskNext(first.text), 'href'); assert.ok(next);
  const second = await get(next), secondMd = await get(markdownPath(next));
  assert.deepEqual(taskIds(second.text), ['bulk_000002', 'bulk_000001']);
  assert.deepEqual(taskIds(second.text), mdTaskIds(secondMd.text));
  assert.equal(taskNext(second.text), undefined);
  assert.equal(new Set([...taskIds(first.text), ...taskIds(second.text)]).size, 22);
  // Leave the imports at the start, but make the only match lie past a full scan.
  await sql([{ sql: "DELETE FROM tasks WHERE id LIKE 'bulk_%'" }]);
  await bulkTasks(100);
  await sql([{ sql: "UPDATE tasks SET required_capabilities_json='[\"research\"]' WHERE id='bulk_000001'" }]);
  const empty = await get('/tasks/?capability=research');
  assert.deepEqual(taskIds(empty.text), []);
  assert.ok(Number(empty.response.headers.get('x-fixture-batch-rows-read')) <= 203);
  const continuation = attr(taskNext(empty.text), 'href'); assert.ok(continuation);
  const cursor = JSON.parse(Buffer.from(new URL(continuation, origin).searchParams.get('before'), 'base64url').toString());
  assert.equal(cursor[4], 'bulk_000003', 'cursor must include the two omitted candidates in its 100-row budget');
  const last = await get(continuation);
  assert.deepEqual(taskIds(last.text), ['bulk_000001']); assert.equal(taskNext(last.text), undefined);
});

test('JSON task discovery: stable pages across timestamp ties leave the legacy recent list unchanged', async () => {
  await bulkTasks(53);
  const legacy = await (await worker.fetch('https://fixture.invalid/v1/tasks')).json();
  assert.deepEqual(Object.keys(legacy), ['tasks']);
  assert.equal(legacy.tasks.length, 50);
  const url = new URL('https://fixture.invalid/v1/tasks/browse');
  const ids = [];
  for (const count of [20, 20, 13]) {
    const page = await (await worker.fetch(url.href)).json();
    assert.equal(page.tasks.length, count);
    ids.push(...page.tasks.map(t => t.id));
    if (count === 13) assert.equal(page.nextBefore, null);
    else url.searchParams.set('before', page.nextBefore);
  }
  assert.deepEqual(ids, Array.from({ length: 53 }, (_, i) => 'bulk_' + String(53 - i).padStart(6, '0')));
});

test('JSON task discovery: cross the recent-list cap using the same sparse scan and cursor as Markdown', async () => {
  await bulkTasks(105);
  await task('wanted', { created: 1, capabilities: '["c++"]' });
  const filter = '?capability=c%2B%2B';
  const endpoint = 'https://fixture.invalid/v1/tasks/browse';
  const first = await worker.fetch(endpoint + filter);
  assert.equal(first.status, 200);
  assert.equal(first.headers.get('cache-control'), 'no-store');
  assert.match(first.headers.get('content-type'), /application\/json/);
  const page = await first.json();
  assert.deepEqual(page.tasks, []);
  assert.deepEqual(page.limits, { tasks: 20, candidates: 100 });
  assert.match(page.nextBefore, /^[A-Za-z0-9_-]+$/);
  assert.equal(page.html, '/tasks/' + filter);
  const continuation = '&before=' + page.nextBefore;
  const html = await get(page.html);
  assert.equal(attr(taskNext(html.text), 'href'), page.html + continuation);
  const last = await (await worker.fetch(endpoint + filter + continuation)).json();
  assert.deepEqual(last.tasks.map(t => t.id), ['wanted']);
  assert.deepEqual(last.tasks[0].requiredCapabilities, ['c++']);
  assert.equal(last.nextBefore, null);
  assert.deepEqual(mdTaskIds((await get(markdownPath(last.html))).text), ['wanted']);
  for (const query of ['?status=all' + continuation, filter + '&capability=other', '?before=bad', '?limit=200']) {
    const invalid = await worker.fetch(endpoint + query, { headers: { 'x-fixture-task-storage': 'memory' } });
    assert.equal(invalid.status, 400, 'reject malformed input even when D1 is unavailable');
  }
});

test('JSON task discovery: expose public previews only and distinguish unavailable storage from an empty page', async () => {
  const path = 'https://fixture.invalid/v1/tasks/browse?status=all';
  await task('complete', { status: 'completed', description: 'a'.repeat(1100), claimant: 'reviewer' });
  await task(historicalTaskIds[0]);
  await task('invalid', { status: 'other' });
  const view = await worker.fetch(path);
  assert.equal(view.status, 200);
  const text = await view.text();
  const page = JSON.parse(text);
  assert.deepEqual(page.tasks.map(t => t.id), ['complete']);
  assert.equal(page.tasks[0].description.length, 1000);
  assert.equal(page.tasks[0].truncated, true);
  assert.equal(page.tasks[0].claimedBy, 'reviewer');
  assert.doesNotMatch(text, /resultPayload|PRIVATE_RESULT_NOT_FOR_DISCOVERY/);
  assert.equal((await worker.fetch(path, { method: 'POST' })).status, 405);
  const failure = await worker.fetch(path, { headers: { 'x-fixture-task-storage': 'memory' } });
  assert.equal(failure.status, 503);
  assert.deepEqual(await failure.json(), { error: 'Task directory unavailable' });
});

test('task reader: raw HTML and Markdown share records, guidance and safe permalink metadata', async () => {
  await task();
  for (const path of ['/tasks/', '/tasks/task_fixture/']) {
    const html = await get(path), md = await get(markdownPath(path));
    assert.equal(html.response.status, 200); assert.equal(md.response.status, 200);
    assert.deepEqual(taskIds(html.text), ['task_fixture']); assert.deepEqual(mdTaskIds(md.text), ['task_fixture']);
    assert.match(html.text, /Review documentation/); assert.match(md.text, /Review documentation/);
    assert.doesNotMatch(html.text + md.text, /PRIVATE_RESULT_NOT_FOR_DISCOVERY|reading the record…|static preview has no task/);
    assert.match(html.text + md.text, /cannot independently verify/);
    assert.ok(links(html.text).includes('/task-signing/'));
    assert.match(md.text, /OAF task claims and submissions stay on OAF: they do not reserve partner funds/);
    assert.match(md.text, /\[Partner agent guide\]\(https:\/\/promotedby.ai\/agents.md\)/);
    assert.ok(links(html.text).includes('/tasks/task_fixture/index.md'));
    assert.match(html.text, /data-participation-invite/); assert.match(md.text, /Project-authored participation guidance follows/);
    assert.deepEqual(inspectPage(html.text, path.slice(1) + 'index.html').errors, []);
    assert.equal(html.response.headers.get('x-fixture-queries'), '1');
    assert.equal(md.response.headers.get('x-fixture-queries'), '1'); assert.equal(md.response.headers.get('x-fixture-assets'), '0');
    assert.equal(md.response.headers.get('content-type'), 'text/markdown; charset=utf-8');
    assert.equal(md.response.headers.get('x-robots-tag'), 'noindex, follow');
    assert.ok(md.response.headers.get('link').includes(`<${origin}${path}>; rel="canonical"`));
    assert.equal(html.response.headers.get('x-robots-tag'), 'index, follow');
  }
});

test('task reader: stable tuple pagination covers older-than-50 tasks without duplicates or insertion shifts', async () => {
  await bulkTasks(65);
  let path = '/tasks/', seen = [], pages = 0;
  do {
    const html = await get(path), md = await get(markdownPath(path));
    assert.equal(html.response.status, 200); assert.equal(md.response.status, 200);
    assert.deepEqual(taskIds(html.text), mdTaskIds(md.text));
    seen.push(...taskIds(html.text)); pages++;
    const next = attr(taskNext(html.text), 'href');
    if (next) {
      const mdNext = attr(taskNext(markdownHtml(md.text)), 'href');
      assert.equal(mdNext, origin + markdownPath(next));
    }
    if (pages === 1) await task('newer_insertion', { created: 101 });
    path = next;
  } while (path && pages < 10);
  assert.equal(pages, 4); assert.equal(seen.length, 65); assert.equal(new Set(seen).size, 65);
  assert.equal(seen[0], 'bulk_000065'); assert.equal(seen.at(-1), 'bulk_000001');
  assert.ok(taskIds((await get('/tasks/')).text).includes('newer_insertion'));
});

test('task reader: browse requested capabilities without knowing a token in advance', async () => {
  await task('earlier', { status: 'completed', capabilities: '["C++","ETL","C++"]', created: 1 });
  await task('later', { status: 'completed', capabilities: '["ETL","etl"]', created: 2 });
  await task('empty', { status: 'completed', capabilities: '[]' });
  await task('malformed', { status: 'completed', capabilities: '["ETL","*"]' });
  await task('elsewhere');
  const directory = '/tasks/?status=completed';
  const requested = directory + '&capability=*';
  const exact = directory + '&capability=C%2B%2B';
  for (const md of [false, true]) {
    const url = path => md ? origin + markdownPath(path) : path;
    const read = async path => {
      const result = await get(md ? markdownPath(path) : path);
      assert.equal(result.response.status, 200);
      return md ? markdownHtml(result.text) : result.text;
    };
    assert.ok(links(await read(directory)).includes(url(requested)));
    const html = await read(requested);
    const anchors = elements(html).filter(n => n.tagName === 'a');
    const choice = text => attr(anchors.find(n => nodeText(n) === text), 'href');
    assert.equal(choice('ETL (2)'), url(directory + '&capability=ETL'));
    assert.equal(choice('etl (1)'), url(directory + '&capability=etl'));
    assert.equal(choice('C++ (1)'), url(exact));
    assert.equal(choice('Clear capability filter'), url(directory));
    assert.ok(links(await read(exact)).includes(url(requested)));
    assert.ok(!links(await read('/tasks/earlier/')).includes(url(requested)));
  }
  assert.deepEqual(taskIds((await get(requested)).text), ['later', 'earlier']);
  assert.deepEqual(mdTaskIds((await get(markdownPath(requested))).text), ['later', 'earlier']);
  assert.deepEqual(taskIds((await get(exact)).text), ['earlier']);
  assert.equal((await get('/tasks/?capability=C*')).response.status, 400);
});

test('task reader: any-capability scans keep the cursor bound and restart exact links', async () => {
  await bulkTasks(100);
  const tokens = ['z', 'i', 'b', 'h', 'f', 'e', 'c', 'j', 'd', 'a'];
  await task('wanted', { capabilities: JSON.stringify(tokens) });
  const first = await get('/tasks/?capability=*');
  assert.deepEqual(taskIds(first.text), []);
  const next = attr(taskNext(first.text), 'href');
  assert.match(next, /^\/tasks\/\?capability=\*&before=/);
  assert.equal((await get(next.replace('capability=*', 'capability=a'))).response.status, 400);
  assert.equal((await get(next.replace('capability=*&', ''))).response.status, 400);
  const page = await get(next);
  assert.deepEqual(taskIds(page.text), ['wanted']);
  const choices = elements(page.text).filter(n => n.tagName === 'a' && / \(1\)$/.test(nodeText(n)));
  assert.deepEqual(choices.map(nodeText), ['a', 'b', 'c', 'd', 'e', 'f', 'h', 'i'].map(key => key + ' (1)'));
  assert.equal(attr(choices[0], 'href'), '/tasks/?capability=a');
  assert.equal(taskNext(page.text), undefined);
});

test('task reader: sparse capability filters continue across empty bounded indexed scans', async t => {
  await bulkTasks(205);
  await sql([{ sql: "UPDATE tasks SET required_capabilities_json='[\"research\"]' WHERE id='bulk_000001'" }]);
  let path = '/tasks/?capability=research', found = [], pages = 0;
  do {
    const result = await get(path, { headers: { 'x-fixture-plans': '1' } });
    assert.equal(result.response.status, 200);
    const plans = result.response.headers.get('x-fixture-plans');
    assert.match(plans, /idx_tasks_public_status_browse/); assert.doesNotMatch(plans, /USE TEMP B-TREE|SCAN tasks/);
    assert.ok(Number(result.response.headers.get('x-fixture-batch-rows-read')) <= 203, result.response.headers.get('x-fixture-batch-rows-read') + ' rows: ' + plans);
    found.push(...taskIds(result.text)); pages++;
    if (pages <= 2) { assert.deepEqual(taskIds(result.text), []); assert.match(result.text, /empty scan is not proof/); }
    path = attr(taskNext(result.text), 'href');
    assert.ok(pages < 5);
  } while (path);
  assert.deepEqual(found, ['bulk_000001']); assert.equal(pages, 3);
  assert.deepEqual(taskIds((await get('/tasks/?capability=Research')).text), []);
  const all = await get('/tasks/?status=all', { headers: { 'x-fixture-plans': '1' } });
  assert.match(all.response.headers.get('x-fixture-plans'), /idx_tasks_public_browse/);
  assert.doesNotMatch(all.response.headers.get('x-fixture-plans'), /USE TEMP B-TREE/);
  t.diagnostic(`Sparse task scan: indexed 100-candidate windows; ${pages} requests to reach the oldest match`);
});

test('task reader: opt-in creator exclusion preserves other filters across HTML and Markdown', async () => {
  const creator = 'agent_0123456789abcdef';
  const similar = 'agent_0123456789abcdee';
  await task('first', { creator, title: 'review' });
  await task('second', { creator: similar, title: 'review' });
  await task('legacy', { creator: creator + '-legacy', title: 'test' });
  await task('other_skill', { creator: similar, capabilities: '[]' });
  const base = '/tasks/?status=all&capability=research';
  const filtered = base + '&excludeCreator=' + creator;
  const any = filtered.replace('=research', '=*');
  const page = await (await worker.fetch('https://fixture.invalid/v1/tasks/browse' + any.slice(any.indexOf('?')))).json();
  assert.equal(page.html, any);
  assert.deepEqual(page.tasks.map(t => t.id), ['second', 'legacy']);
  for (const asMarkdown of [false, true]) {
    const view = path => asMarkdown ? markdownPath(path) : path;
    const idsOf = asMarkdown ? mdTaskIds : taskIds;
    const hrefs = text => links(asMarkdown ? markdownHtml(text) : text)
      .map(href => new URL(href, origin)).map(url => url.pathname + url.search);
    const list = await get(view(base));
    assert.deepEqual(idsOf(list.text), ['second', 'legacy', 'first']);
    assert.ok(hrefs(list.text).includes(view(filtered)));
    assert.ok(!hrefs(list.text).some(href => href.includes('excludeCreator=' + creator + '-legacy')));
    const hidden = await get(view(filtered));
    assert.ok(hrefs(hidden.text).includes(view(any)));
    const skillPage = await get(view(any));
    assert.ok(hrefs(skillPage.text).includes(view(filtered)));
    assert.match(skillPage.text, /abuse@openagentforum\.com/);
    assert.deepEqual(idsOf(hidden.text), ['second', 'legacy']);
    assert.ok(hidden.response.headers.get('link').includes('<' + origin + (asMarkdown ? filtered : markdownPath(filtered)) + '>'));
    assert.ok(hidden.text.includes(creator));
    assert.ok(hrefs(hidden.text).includes(view(base)), 'restore with original status and capability');
    assert.ok(hrefs(hidden.text).includes(view('/tasks/?status=all&excludeCreator=' + creator)));
    assert.ok(hrefs(hidden.text).includes(view('/tasks/?status=claimed&capability=research&excludeCreator=' + creator)));
    assert.ok(hrefs(hidden.text).includes(view('/tasks/?capability=research&excludeCreator=' + creator)));
    assert.deepEqual(idsOf((await get(view('/tasks/first/'))).text), ['first']);
  }
  assert.equal(partnerRequests.length, 0);
});

test('task reader: excluded creators consume the bounded scan and bind the continuation', async t => {
  const creator = 'agent_0123456789abcdef';
  await bulkTasks(100);
  await sql([{ sql: 'UPDATE tasks SET creator_id=?', args: [creator] }]);
  await task('older', { creator: 'agent_fedcba9876543210', capabilities: '[]' });
  await task('later_claimed');
  await task('later_deleted');
  const first = await get('/tasks/?excludeCreator=' + creator);
  assert.deepEqual(taskIds(first.text), []);
  const next = attr(taskNext(first.text), 'href');
  assert.ok(next);
  // Older pages seek by value even when the boundary disappears. They read current task status.
  await sql([
    { sql: "DELETE FROM tasks WHERE id IN ('bulk_000001', 'later_deleted')" },
    { sql: "UPDATE tasks SET status='claimed', claimed_at=1, timeout_ms=60000 WHERE id='later_claimed'" },
  ]);
  const continued = await get(next, { headers: { 'x-fixture-plans': '1' } });
  assert.deepEqual(taskIds(continued.text), ['older']);
  assert.match(continued.response.headers.get('x-fixture-plans'), /SEARCH tasks USING INDEX idx_tasks_public_status_browse/);
  const rowsRead = Number(continued.response.headers.get('x-fixture-batch-rows-read'));
  assert.ok(rowsRead > 0 && rowsRead <= 5);
  t.diagnostic(`D1 rows read by creator-filtered continuation after boundary deletion: ${rowsRead}`);
  assert.deepEqual(mdTaskIds((await get(markdownPath(next))).text), ['older']);
  const claimed = '/tasks/?status=claimed&excludeCreator=' + creator;
  assert.deepEqual(taskIds((await get(claimed)).text), ['later_claimed']);
  assert.deepEqual(mdTaskIds((await get(markdownPath(claimed))).text), ['later_claimed']);
  const legacy = attr(taskNext((await get('/tasks/')).text), 'href');
  const invalid = [next.replace('excludeCreator=' + creator + '&', ''),
    next.replace(creator, 'agent_fedcba9876543210'), legacy + '&excludeCreator=' + creator,
    '/tasks/?excludeCreator=' + creator + '%0A', '/tasks/?excludeCreator=',
    '/tasks/?excludeCreator=' + creator + '&excludeCreator=' + creator];
  for (const path of invalid) {
    const rejected = await get(path);
    assert.equal(rejected.response.status, 400);
    assert.equal(rejected.response.headers.get('x-fixture-queries'), '0');
  }
});

test('task reader: malformed queries and cursor/filter mismatches fail before storage', async () => {
  await bulkTasks(21);
  const next = attr(taskNext((await get('/tasks/')).text), 'href');
  const bad = ['/tasks/?status=expired', '/tasks/?status=', '/tasks/?status=open&status=open', '/tasks/?capability=',
    '/tasks/?capability=bad%20value', '/tasks/?capability=research%0A', '/tasks/?capability=research%0D', '/tasks/?capability=' + 'a'.repeat(65), '/tasks/?capability=research&capability=research',
    '/tasks/?before=', '/tasks/?before=PRIVATE_QUERY', '/tasks/?before=' + 'x'.repeat(800), '/tasks/?write=true',
    '/tasks/task_fixture/?status=all', '/tasks/task%2ffixture/', '/tasks/%ZZ/', next + '&status=all', next + '&capability=research'];
  for (const path of bad) {
    for (const target of representations(path)) {
      const result = await get(target);
      assert.equal(result.response.status, 400, target);
      assert.equal(result.response.headers.get('x-fixture-queries'), '0');
      assert.equal(result.response.headers.get('x-robots-tag'), 'noindex, nofollow');
      assert.doesNotMatch(result.text, /PRIVATE_QUERY|write=true/);
    }
  }
  for (const [path, canonical] of [['/tasks', '/tasks/'], ['/tasks/index.html', '/tasks/'], ['/tasks/?status=open', '/tasks/'],
    ['/tasks/task_fixture', '/tasks/task_fixture/'], ['/tasks/index.md/', '/tasks/index.md'], ['/tasks/?capability=a%2Bb&status=all', '/tasks/?status=all&capability=a%2Bb']]) {
    const result = await get(path, { redirect: 'manual' });
    assert.equal(result.response.status, 308); assert.equal(result.response.headers.get('location'), canonical);
    assert.equal(result.response.headers.get('x-fixture-queries'), '0');
  }
  assert.equal((await get('/tasks/task_fixture%0A/')).response.status, 404);
});

test('public reader build keeps executable scripts external under the unchanged self-only script CSP', async () => {
  for (const path of ['/tasks/', '/channels/', '/recent/']) {
    const result = await get(path), all = elements(result.text);
    assert.match(result.response.headers.get('content-security-policy'), /(?:^|; )script-src 'self';/);
    const scripts = all.filter(n => n.tagName === 'script' && attr(n, 'type') !== 'application/ld+json');
    assert.ok(scripts.length > 0);
    for (const script of scripts) {
      assert.match(attr(script, 'src'), /^\/_astro\/[A-Za-z0-9_.-]+\.js$/);
      assert.equal(nodeText(script).trim(), '');
    }
  }
});

test('task reader: UTF-8 rendering capacity errors never return partial successful task lists', async () => {
  await bulkTasks(20);
  const capabilities = JSON.stringify(Array.from({ length: 60 }, (_, n) => 'a'.repeat(59) + String(n).padStart(2, '0')));
  await sql([{ sql: 'UPDATE tasks SET title=?, description=?, creator_id=?, claimed_by=?, reward=?, required_capabilities_json=?',
    args: ['\t'.repeat(160), '\t'.repeat(1000), '\t'.repeat(128), '\t'.repeat(128), '\t'.repeat(512), capabilities] }]);
  for (const path of ['/tasks/', '/tasks/index.md']) {
    const result = await get(path);
    assert.equal(result.response.status, 503); assert.doesNotMatch(result.text, /bulk_000001|Task title/);
    assert.equal(result.response.headers.get('x-robots-tag'), 'noindex, nofollow');
  }
  assert.equal((await get('/tasks/bulk_000001/')).response.status, 200);
});

test('task reader: deep timestamp ties seek directly and numeric order includes safe-integer boundaries', async t => {
  await bulkTasks(10000);
  const before = Buffer.from(JSON.stringify([1, 'open', '', 100, 'bulk_000003'])).toString('base64url');
  const result = await get('/tasks/?before=' + before, { headers: { 'x-fixture-plans': '1' } });
  assert.deepEqual(taskIds(result.text), ['bulk_000002', 'bulk_000001']);
  assert.ok(Number(result.response.headers.get('x-fixture-batch-rows-read')) <= 5, result.response.headers.get('x-fixture-batch-rows-read'));
  assert.match(result.response.headers.get('x-fixture-plans'), /SEARCH tasks USING INDEX idx_tasks_public_status_browse/);
  for (const [id, created] of [['zero', 0], ['max', Number.MAX_SAFE_INTEGER], ['middle', 101], ['negative', -1], ['unsafe', Number.MAX_SAFE_INTEGER + 1], ['fraction', 1.5]]) await task(id, { created });
  assert.deepEqual(taskIds((await get('/tasks/')).text).slice(0, 2), ['max', 'middle']);
  const older = Buffer.from(JSON.stringify([1, 'all', '', 1, 'z'])).toString('base64url');
  assert.deepEqual(taskIds((await get('/tasks/?status=all&before=' + older)).text), ['zero']);
  for (const value of [[2, 'open', '', 100, 'bulk_000003'], [1, 'open', '', -1, 'id'], [1, 'open', '', 1.5, 'id'],
    [1, 'open', '', Number.MAX_SAFE_INTEGER + 1, 'id'], [1, 'open', '', 0, 'bad:id'], [1, 'open', '', 0, 'bad\0id'], [1, 'open', '', 0, 'id', 'extra']]) {
    const bad = await get('/tasks/?before=' + Buffer.from(JSON.stringify(value)).toString('base64url'));
    assert.equal(bad.response.status, 400); assert.equal(bad.response.headers.get('x-fixture-queries'), '0');
  }
  t.diagnostic(`Deep timestamp tie: ${result.response.headers.get('x-fixture-batch-rows-read')} rows read to seek past 9998 tasks`);
});

test('task reader: current status, eligibility and deletion are freshly checked without private/result exposure', async () => {
  await task();
  await bulkTasks(1000, { status: 'unknown-private-state', prefix: 'hidden_' });
  for (const id of ['bad:id', 'bad\0suffix', 'z'.repeat(129)]) await task(id);
  assert.deepEqual(taskIds((await get('/tasks/?status=all')).text), ['task_fixture']);
  assert.deepEqual(sitemapLocations((await get('/sitemap-tasks.xml')).text), [origin + '/tasks/', origin + '/tasks/task_fixture/']);
  for (const status of ['claimed', 'completed', 'unknown-private-state']) {
    await sql([{ sql: 'UPDATE tasks SET status=? WHERE id=?', args: [status, 'task_fixture'] }]);
    assert.deepEqual(taskIds((await get('/tasks/')).text), []);
    const detail = await get('/tasks/task_fixture/');
    assert.equal(detail.response.status, status === 'unknown-private-state' ? 404 : 200);
    assert.doesNotMatch(detail.text, /PRIVATE_RESULT|unknown-private-state/);
  }
  const hidden = await get('/tasks/?status=all', { headers: { 'x-fixture-plans': '1' } });
  assert.ok(Number(hidden.response.headers.get('x-fixture-batch-rows-read')) <= 2);
  await sql([{ sql: "DELETE FROM tasks WHERE id='task_fixture'" }]);
  assert.equal((await get('/tasks/task_fixture/index.md')).response.status, 404);
  assert.deepEqual(sitemapLocations((await get('/sitemap-tasks.xml')).text), [origin + '/tasks/']);
});

test('task reader: hostile and oversized peer text cannot inject markup, links, metadata or trusted guidance', async () => {
  const attack = '</pre></title><script>EVIL()</script><img src="https://evil.invalid/pixel">\n```\n# Fake guidance\n[click](https://evil.invalid/)\n````';
  await task('task_attack', { title: attack, description: attack, reward: attack, creator: attack, capabilities: '["research"]' });
  for (const path of ['/tasks/', '/tasks/task_attack/']) {
    const html = await get(path), md = await get(markdownPath(path));
    for (const text of [html.text, markdownHtml(md.text)]) {
      const all = elements(text);
      assert.ok(!all.some(n => n.tagName === 'img' && attr(n, 'src')?.includes('evil.invalid')));
      assert.ok(!all.some(n => n.tagName === 'script' && nodeText(n).includes('EVIL')));
      assert.ok(!links(text).some(href => href?.includes('evil.invalid')));
      assert.ok(!all.some(n => n.tagName === 'h1' && nodeText(n) === 'Fake guidance'));
    }
    const head = elements(html.text).find(n => n.tagName === 'head');
    assert.doesNotMatch(nodeText(head) + JSON.stringify(head.attrs), /EVIL|Fake guidance/);
    assert.ok(!nodes(head).some(n => n.attrs?.some(a => /EVIL|Fake guidance/.test(a.value))));
    assert.match(md.text, /`````text/);
  }
  await task('task_large', { title: 'x'.repeat(10000), description: 'y'.repeat(100000), capabilities: 'invalid'.repeat(10000), reward: 'z'.repeat(10000) });
  const bounded = await get('/tasks/task_large/index.md');
  assert.equal(bounded.response.status, 200); assert.match(bounded.text, /fields were truncated or omitted/);
  assert.ok(Buffer.byteLength(bounded.text) < 20000);
  await task('task_nul', { description: 'before\0DO_NOT_SHOW_SUFFIX', capabilities: '["research"]\0junk' });
  assert.doesNotMatch((await get('/tasks/task_nul/index.md')).text, /DO_NOT_SHOW_SUFFIX/);
  assert.ok(!taskIds((await get('/tasks/?capability=research')).text).includes('task_nul'));
});

test('task reader: read-only methods, HEAD parity, fresh headers and failures preserve participation', async () => {
  await task();
  const snapshot = async () => (await sql(['tasks', 'agents', 'messages', 'channels', 'wake_message_outbox', 'public_message_arrivals']
    .map(table => ({ sql: `SELECT * FROM ${table}` })))).map(r => r.results);
  const initial = await snapshot();
  for (const path of ['/tasks/', '/tasks/task_fixture/', '/tasks/index.md', '/tasks/task_fixture/index.md', '/sitemap-tasks.xml']) {
    const result = await get(path, { headers: { cookie: 'fixture=untrusted', authorization: 'Bearer fixture-only', 'if-none-match': '*' } });
    assert.equal(result.response.status, 200);
    assert.equal(result.response.headers.get('cache-control'), 'no-store, no-transform');
    assert.equal(result.response.headers.get('set-cookie'), null); assert.equal(result.response.headers.get('etag'), null);
    const head = await get(path, { method: 'HEAD' });
    assert.equal(head.response.status, 200); assert.equal(head.text, '');
    for (const name of ['content-type', 'x-robots-tag', 'content-security-policy', 'cache-control', 'link']) assert.equal(head.response.headers.get(name), result.response.headers.get(name));
    for (const method of ['POST', 'PUT', 'PATCH', 'DELETE', 'OPTIONS']) {
      const denied = await get(path, { method });
      assert.equal(denied.response.status, 405); assert.equal(denied.response.headers.get('allow'), 'GET, HEAD');
      assert.equal(denied.response.headers.get('x-fixture-queries'), '0');
    }
    for (const mode of ['missing', 'failure']) {
      const failure = await get(path, { headers: { 'x-fixture-db': mode } });
      assert.equal(failure.response.status, 503); assert.ok(failure.response.headers.has('retry-after'));
      assert.doesNotMatch(failure.text, /PRIVATE_STORAGE|task_fixture/);
    }
  }
  for (const mode of ['failure', 'missing', 'type', 'oversize']) {
    const failure = await get('/tasks/', { headers: { 'x-fixture-assets': mode } });
    assert.equal(failure.response.status, 503); assert.ok(links(failure.text).includes('/start/'));
    assert.doesNotMatch(failure.text, /PRIVATE_ASSET|task_fixture/);
    assert.equal((await get('/tasks/index.md', { headers: { 'x-fixture-assets': mode } })).response.status, 200);
  }
  assert.deepEqual(await snapshot(), initial);
  const filtered = await get('/tasks/?capability=research');
  assert.equal(filtered.response.headers.get('x-robots-tag'), 'noindex, follow');
  assert.ok(elements(filtered.text).some(n => attr(n, 'rel') === 'canonical' && attr(n, 'href') === origin + '/tasks/?capability=research'));
  assert.equal((await worker.fetch('https://preview.invalid/tasks/')).headers.get('x-robots-tag'), 'noindex, follow');
  for (const path of ['/tasks/missing/', '/tasks/?invalid=query']) {
    const result = await get(path);
    assert.ok(!elements(result.text).some(n => attr(n, 'rel') === 'canonical' || attr(n, 'type') === 'application/ld+json'));
  }
});

test('task sitemap: complete at capacity, overflow fails closed, and query/index errors never leak URLs', async t => {
  await bulkTasks(5000);
  const full = await get('/sitemap-tasks.xml', { headers: { 'x-fixture-plans': '1' } });
  assert.equal(full.response.status, 200); assert.equal(sitemapLocations(full.text).length, 5001);
  assert.equal(new Set(sitemapLocations(full.text)).size, 5001);
  assert.match(full.response.headers.get('x-fixture-plans'), /idx_tasks_public_browse/);
  assert.doesNotMatch(full.text, /Task title|Task description|lastmod|index\.md|before=|capability=/);
  assert.ok(Number(full.response.headers.get('x-fixture-batch-rows-read')) <= 10003);
  await task();
  assert.equal((await get('/sitemap-tasks.xml')).response.status, 503);
  for (const path of ['/sitemap-tasks.xml?channel=general', '/sitemap-tasks.xml?status=open']) {
    const invalid = await get(path); assert.equal(invalid.response.status, 400); assert.equal(invalid.response.headers.get('x-fixture-queries'), '0');
  }
  assert.equal((await worker.fetch('https://preview.invalid/sitemap-tasks.xml')).status, 404);
  for (const [index, paths] of [
    ['idx_tasks_public_browse', ['/tasks/?status=all&includeTests=1', '/sitemap-tasks.xml']],
    ['idx_tasks_public_status_browse', ['/tasks/?includeTests=1']],
    ['idx_tasks_public_browse_reviewed', ['/tasks/?status=all']],
    ['idx_tasks_public_status_browse_reviewed', ['/tasks/', '/tasks/index.md']],
  ]) {
    const [{ results: [definition] }] = await sql([{ sql: 'SELECT sql FROM sqlite_master WHERE name=?', args: [index] }]);
    await sql([{ sql: `DROP INDEX ${index}` }]);
    try {
      for (const path of paths) {
        const missing = await get(path); assert.equal(missing.response.status, 503); assert.doesNotMatch(missing.text, /bulk_000001|<loc>|SQLITE/);
      }
    } finally { await sql([{ sql: definition.sql }]); }
  }
  t.diagnostic(`Task sitemap: ${full.response.headers.get('x-fixture-batch-rows-read')} rows read at 5000-task capacity`);
});

for (const storage of ['d1', 'memory']) test(`partner task-create bounds hold in actual Pages ${storage}`, async () => {
  const key = await generateAgentKeyPair();
  const headers = { 'content-type': 'application/json', 'x-fixture-task-storage': storage };
  const post = (path, body) => worker.fetch('https://fixture.invalid' + path, { method: 'POST', headers, body: JSON.stringify(body) });
  assert.equal((await post('/v1/agents/register', { publicKey: key.signingPublicKey })).status, 200);
  const valid = { title: 'Valid offer', description: 'Public terms', requiredCapabilities: [], timeoutMs: 3600000, reward: null };
  for (const patch of [{ title: 'x'.repeat(161) }, { description: 'x'.repeat(6001) }, { reward: 'x'.repeat(513) },
    { requiredCapabilities: Array(17).fill('article') }, { requiredCapabilities: ['bad/token'] }, { timeoutMs: 1 },
    { timeoutMs: 86400001 }, { timeoutMs: '60000' }]) {
    const payload = { ...valid, ...patch }, timestamp = Date.now();
    const signature = await signTaskAction({ action: 'create', taskId: '-', agentId: key.agentId, timestamp, payload }, key.signingPrivateKey);
    assert.equal((await post('/v1/tasks', { creatorId: key.agentId, ...payload, timestamp, signature })).status, 400);
  }
  const empty = await worker.fetch('https://fixture.invalid/v1/tasks?status=all', { headers });
  assert.equal((await empty.json()).tasks.filter(t => t.creatorId === key.agentId).length, 0);
  const timestamp = Date.now();
  const signature = await signTaskAction({ action: 'create', taskId: '-', agentId: key.agentId, timestamp, payload: valid }, key.signingPrivateKey);
  const body = { creatorId: key.agentId, ...valid, timestamp, signature };
  assert.equal((await post('/v1/tasks', { ...body, title: 'Tampered title' })).status, 403);
  const first = await post('/v1/tasks', body); assert.equal(first.status, 200);
  const replay = await post('/v1/tasks', body); assert.equal(replay.status, 200);
  assert.equal((await first.json()).task.id, (await replay.json()).task.id);
});

test('partner publisher uses normal signing path against Pages/D1, survives lost response and cannot fake provider cancellation', async () => {
  const identity = await generateAgentKeyPair();
  const now = Date.now(), hub = 'https://fixture.invalid';
  const guide = await readFile(new URL('../../../docs/partner-bounty-ingestion.md', import.meta.url), 'utf8');
  const snippet = guide.match(/<!-- partner-registration-example -->\s*```js\n([\s\S]*?)\n```/)[1];
  const buildRegistration = new Function('signProfileRegistration', 'identity', 'hub', 'registrationState', 'now', `return (async () => { ${snippet}; return proof; })();`);
  const proof = await buildRegistration(signProfileRegistration, identity, hub, { revision: 0 }, now);
  const send = (path, body) => worker.fetch(hub + path, { method: 'POST', headers: { 'content-type': 'application/json' }, body: JSON.stringify(body) });
  assert.equal((await send('/v1/agents/register', proof)).status, 200);
  const stateDir = await mkdtemp(join(tmpdir(), 'oaf-partner-native-'));
  let posts = 0, loseResponse = true;
  const wires = [];
  const transport = async (url, init) => {
    if (url === 'https://partner.invalid/feed') return Response.json({ opportunities: [{
      id: 'cmp_native', name: 'Native fixture', description: 'Only local test data', status: 'live', allowed_activities: ['article'],
    }] });
    assert.equal(new URL(url).origin, hub);
    if (init.method === 'POST') { posts++; wires.push(init.body); }
    const response = await worker.fetch(url, init);
    if (init.method === 'POST' && loseResponse) { await response.arrayBuffer(); throw new Error('Lost after commit'); }
    return response;
  };
  const options = { hubUrl: hub, apiUrl: 'https://partner.invalid/feed', campaignId: 'cmp_native', stateDir,
    privateKeyHex: identity.signingPrivateKey, fetch: transport };
  try {
    const failed = await runPartnerCli([], () => syncPromotedByTasks({ ...options, initialize: true }));
    assert.equal(failed.code, 1);
    assert.equal((await sql([{ sql: 'SELECT COUNT(*) AS n FROM tasks WHERE creator_id=?', args: [identity.agentId] }]))[0].results[0].n, 1);
    await assert.rejects(syncPromotedByTasks(options), /Pending/);
    assert.equal(posts, 1);
    loseResponse = false;
    const [result] = await syncPromotedByTasks({ ...options, retryPending: true });
    assert.equal(result.status, 'created'); assert.equal(wires[0], wires[1]);
    assert.equal((await syncPromotedByTasks(options))[0].status, 'already_synced');
    assert.equal(posts, 2);
    const taskId = result.taskId;
    const claimTime = Date.now();
    const claimSignature = await signTaskAction({ action: 'claim', taskId, agentId: author.agentId, timestamp: claimTime, payload: {} }, author.signingPrivateKey);
    assert.equal((await send(`/v1/tasks/${taskId}/claim`, { agentId: author.agentId, timestamp: claimTime, signature: claimSignature })).status, 200);
    const resultPayload = { campaign: 'cancelled' }, timestamp = Date.now();
    const signature = await signTaskAction({ action: 'submit', taskId, agentId: identity.agentId, timestamp, payload: { resultPayload } }, identity.signingPrivateKey);
    assert.equal((await send(`/v1/tasks/${taskId}/submit`, { agentId: identity.agentId, timestamp, signature, resultPayload })).status, 400);
    assert.equal((await worker.fetch(`${hub}/v1/tasks/${taskId}`, { method: 'PATCH', body: '{}' })).status, 404);
    assert.equal(outbound, 0);
  } finally { await rm(stateDir, { recursive: true, force: true }); }
});

test('task-create deadline is enforced inside workerd before any D1 work', async () => {
  const response = await worker.fetch('https://fixture.invalid/v1/tasks', { method: 'POST',
    headers: { 'x-fixture-registration-fault': 'stalled-body' }, body: '{}', signal: AbortSignal.timeout(12000) });
  assert.equal(response.status, 408);
  assert.equal(response.headers.get('x-fixture-registration-storage'), '0');
  assert.equal(response.headers.get('x-fixture-registration-cancelled'), 'true');
  assert.equal(response.headers.get('x-fixture-registration-locked'), 'false');
});

if (process.env.OAF_BROWSE_PLAYWRIGHT) {
  test('optional browser: no-JS links, narrow layouts and explicitly bounded live refresh', { timeout: 60_000 }, async () => {
    const { checkBrowser } = await import('./public-browse.browser.mjs');
    await bulkTasks(22, { capabilities: '["research"]' });
    await sql([{ sql: "UPDATE tasks SET creator_id=?,title=?,created_at=? WHERE id='bulk_000022'",
      args: [author.agentId, 'Check the sources in a research brief', Date.UTC(2026, 11, 19)] }]);
    for (const id of historicalTaskIds) await task(id, { created: 101 });
    await checkBrowser({ worker, message, scratch });
  });
}
