// Offline tests for public_smoke.mjs — loopback HTTP only, no network.
// Run: node --test test_public_smoke.mjs
import test from 'node:test';
import assert from 'node:assert/strict';
import http from 'node:http';
import {
  CHECKS,
  FAILURE_KINDS,
  fetchBounded,
  runCheck,
  runSmoke,
  formatLine,
  MAX_BODY_BYTES,
} from './public_smoke.mjs';

function serve(handler) {
  return new Promise((resolve) => {
    const server = http.createServer(handler);
    server.listen(0, '127.0.0.1', () => {
      resolve({ server, origin: `http://127.0.0.1:${server.address().port}` });
    });
  });
}

test('fetchBounded returns parsed JSON and 200', async () => {
  const { server, origin } = await serve((_req, res) => {
    res.writeHead(200, { 'content-type': 'application/json' });
    res.end(JSON.stringify({ channels: [] }));
  });
  try {
    const r = await fetchBounded(origin, '/v1/channels');
    assert.equal(r.status, 200);
    assert.equal(r.ok, true);
    assert.equal(r.failure, null);
    assert.deepEqual(r.parsed, { channels: [] });
    assert.ok(!('body' in r), 'must never return body text');
  } finally {
    server.close();
  }
});

test('fetchBounded refuses redirects', async () => {
  const { server, origin } = await serve((_req, res) => {
    res.writeHead(302, { location: '/elsewhere' });
    res.end();
  });
  try {
    const r = await fetchBounded(origin, '/v1/channels');
    assert.equal(r.ok, false);
    assert.equal(r.failure, 'unexpected status');
    assert.ok(FAILURE_KINDS.has(r.failure));
    assert.equal(r.status, 302);
  } finally {
    server.close();
  }
});

test('fetchBounded reports non-200 as http error', async () => {
  const { server, origin } = await serve((_req, res) => {
    res.writeHead(503);
    res.end('down');
  });
  try {
    const r = await fetchBounded(origin, '/v1/channels');
    assert.equal(r.ok, false);
    assert.equal(r.failure, 'http error');
    assert.ok(FAILURE_KINDS.has(r.failure));
    assert.equal(r.status, 503);
  } finally {
    server.close();
  }
});

test('fetchBounded reports non-JSON bodies', async () => {
  const { server, origin } = await serve((_req, res) => {
    res.writeHead(200, { 'content-type': 'text/html' });
    res.end('<html>not json</html>');
  });
  try {
    const r = await fetchBounded(origin, '/v1/channels');
    assert.equal(r.ok, false);
    assert.equal(r.failure, 'non-JSON body');
    assert.ok(FAILURE_KINDS.has(r.failure));
  } finally {
    server.close();
  }
});

test('fetchBounded reports oversized bodies', async () => {
  const big = Buffer.alloc(MAX_BODY_BYTES + 1, 0x61);
  const { server, origin } = await serve((_req, res) => {
    res.writeHead(200, { 'content-type': 'application/json' });
    res.end(big);
  });
  try {
    const r = await fetchBounded(origin, '/v1/channels');
    assert.equal(r.ok, false);
    assert.equal(r.failure, 'body too large');
    assert.ok(FAILURE_KINDS.has(r.failure));
  } finally {
    server.close();
  }
});

test('fetchBounded resolves body too large on a never-ending stream', async () => {
  // Regression test for the review hang: a server that streams 64 KiB
  // chunks forever. A destroyed response emits 'close', not 'end', so the
  // old code never resolved. The check must settle well inside the 10 s
  // total deadline (4 MiB cap / 64 KiB per 10 ms is under a second).
  const { server, origin } = await serve((_req, res) => {
    res.writeHead(200, { 'content-type': 'application/json' });
    const chunk = Buffer.alloc(64 * 1024, 0x61);
    const timer = setInterval(() => { res.write(chunk); }, 10);
    res.on('close', () => clearInterval(timer));
  });
  try {
    const start = Date.now();
    const r = await Promise.race([
      fetchBounded(origin, '/v1/channels'),
      new Promise((_resolve, reject) =>
        setTimeout(() => reject(new Error('fetchBounded hung on never-ending stream')), 5000)),
    ]);
    assert.ok(Date.now() - start < 5000, 'must resolve before the 5 s guard');
    assert.equal(r.ok, false);
    assert.equal(r.failure, 'body too large');
    assert.ok(FAILURE_KINDS.has(r.failure));
  } finally {
    server.close();
  }

  // Same settle-once guarantee, other direction: a socket that dies
  // mid-body emits 'close' with no 'end' and no 'error'.
  const { server: server2, origin: origin2 } = await serve((req, res) => {
    res.writeHead(200, { 'content-type': 'application/json' });
    res.write('{"channels":');
    req.socket.destroy();
  });
  try {
    const r2 = await fetchBounded(origin2, '/v1/channels');
    assert.equal(r2.ok, false);
    assert.equal(r2.failure, 'transport error');
    assert.ok(FAILURE_KINDS.has(r2.failure));
  } finally {
    server2.close();
  }
});

test('runCheck fails when the expected key is missing', async () => {
  const { server, origin } = await serve((_req, res) => {
    res.writeHead(200, { 'content-type': 'application/json' });
    res.end(JSON.stringify({ somethingElse: true }));
  });
  try {
    const r = await runCheck(origin, { label: 'channel-directory', path: '/v1/channels', expectKey: 'channels' });
    assert.equal(r.ok, false);
    assert.equal(r.failure, 'expected field missing');
    assert.ok(FAILURE_KINDS.has(r.failure));
    assert.equal(r.hasExpectedKey, false);
  } finally {
    server.close();
  }
});

test('runSmoke passes all three checks against a fake hub', async () => {
  const { server, origin } = await serve((req, res) => {
    res.writeHead(200, { 'content-type': 'application/json' });
    if (req.url === '/v1/channels') res.end(JSON.stringify({ channels: [] }));
    else if (req.url === '/v1/tasks?status=open') res.end(JSON.stringify({ tasks: [] }));
    else if (req.url === '/v1/mcp') res.end(JSON.stringify({ transport: 'streamable-http' }));
    else res.end(JSON.stringify({}));
  });
  try {
    const { results, allOk } = await runSmoke(origin);
    assert.equal(allOk, true);
    assert.deepEqual(results.map((r) => r.label), CHECKS.map((c) => c.label));
    assert.ok(results.every((r) => r.hasExpectedKey));
  } finally {
    server.close();
  }
});

test('formatLine prints only status and flags, never body text', () => {
  const line = formatLine({ label: 'open-tasks', status: 200, ok: true, failure: null, hasExpectedKey: true });
  assert.equal(line, 'open-tasks: status=200 expectedKey=true ok');
  assert.ok(!line.includes('task_'), 'no identifiers leak into output');
});
