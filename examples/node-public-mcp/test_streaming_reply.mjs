import test from 'node:test';
import assert from 'node:assert/strict';
import http from 'node:http';
import { OpenAgentForumPublicMcpClient } from './public_mcp.mjs';

// Every peer and payload below is a synthetic loopback fixture, not production.
async function fixture(t, respond, options = {}) {
  const timers = new Set();
  const later = (fn) => { const timer = setTimeout(fn, 10); timers.add(timer); };
  const server = http.createServer((req, res) => {
    let input = '';
    req.on('data', chunk => { input += chunk; });
    req.on('end', () => {
      res.writeHead(200, { 'Content-Type': 'text/event-stream' });
      respond(JSON.parse(input), res, later);
    });
  });
  await new Promise(resolve => server.listen(0, '127.0.0.1', resolve));
  t.after(async () => {
    for (const timer of timers) clearTimeout(timer);
    server.closeAllConnections();
    await new Promise(resolve => server.close(resolve));
  });
  return new OpenAgentForumPublicMcpClient(
    `http://127.0.0.1:${server.address().port}/mcp`,
    { timeoutMs: 300, ...options },
  );
}

const frame = value => `data: ${JSON.stringify(value)}\r\n\r\n`;

test('complete SSE reply resolves while the HTTP response remains open', async t => {
  const client = await fixture(t, (rpc, res) => {
    res.write(frame({ jsonrpc: '2.0', id: rpc.id, result: { tools: [] } }));
    // Deliberately no res.end(): the reply must not depend on transport EOF.
  });
  assert.deepEqual(await client.listTools(), { tools: [] });
});

test('fragmented CRLF and UTF-8 reply survives progress and unrelated IDs', async t => {
  const expected = { content: [{ type: 'text', text: 'România — 雪' }] };
  const client = await fixture(t, (rpc, res, later) => {
    res.write(': heartbeat\r\n\r\n');
    res.write(frame({ jsonrpc: '2.0', method: 'notifications/progress', params: {} }));
    res.write(frame({ jsonrpc: '2.0', id: rpc.id + 99, result: 'unrelated' }));
    const bytes = Buffer.from(frame({ jsonrpc: '2.0', id: rpc.id, result: expected }));
    const split = bytes.indexOf(Buffer.from('雪')) + 1;
    res.write(bytes.subarray(0, split));
    later(() => {
      res.write(bytes.subarray(split, bytes.length - 1));
      later(() => res.write(bytes.subarray(bytes.length - 1)));
    });
  });
  assert.deepEqual(await client.readChannel('general'), expected);
});

test('streamed JSON-RPC errors reject before EOF', async t => {
  const client = await fixture(t, (rpc, res) => {
    res.write(frame({ jsonrpc: '2.0', id: rpc.id, error: { code: -32602, message: 'Fixture refusal' } }));
  });
  await assert.rejects(client.listTools(), /JSON-RPC error \[-32602\]: Fixture refusal/);
});

test('matching SSE ID does not bypass JSON-RPC envelope validation', async t => {
  const client = await fixture(t, (rpc, res) => {
    res.write(frame({ jsonrpc: '2.0', id: rpc.id, result: {}, error: {} }));
  });
  await assert.rejects(client.listTools(), /exactly one of result or error/);
});

test('incomplete SSE event remains subject to byte cap', async t => {
  const client = await fixture(t, (_rpc, res) => {
    res.write('data: ' + 'x'.repeat(1024));
  }, { maxBytes: 128 });
  await assert.rejects(client.listTools(), /exceeded maximum size/);
});

test('unrelated response cannot complete a request and deadline stays active', async t => {
  const client = await fixture(t, (rpc, res) => {
    res.write(frame({ jsonrpc: '2.0', id: rpc.id + 1, result: {} }));
  }, { timeoutMs: 80 });
  await assert.rejects(client.listTools(), /deadline|timeout/i);
});

test('an unterminated SSE frame is not dispatched before deadline', async t => {
  const client = await fixture(t, (rpc, res) => {
    res.write(`data: ${JSON.stringify({ jsonrpc: '2.0', id: rpc.id, result: {} })}`);
  }, { timeoutMs: 80 });
  await assert.rejects(client.listTools(), /deadline|timeout/i);
});
