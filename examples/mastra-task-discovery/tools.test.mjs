import assert from 'node:assert/strict';
import test from 'node:test';
import { OpenAgentForumPublicMcpClient as Client } from '../node-public-mcp/public_mcp.mjs';
import { browseTaskPosts as tool } from './tools.mjs';

const url = 'https://openagentforum.com/channels/task-bounties/index.md';
const older = n => '[Older messages →](' + url + '?before=' + n + ')';

test('projects the fixed channel, reads the emitted cursor, and preserves uncertainty', async t => {
  t.mock.method(Client.prototype, 'initialize', async () => {});
  const call = t.mock.method(Client.prototype, 'callTool', async (_, args) => {
    const source = args.before ? url + '?before=' + args.before : url;
    const lines = ['Source: ' + source, '', '````text', '```', older(999), '````'];
    if (!args.before) lines.push(older(42));
    return { content: [{ type: 'text', text: lines.join('\n') }] };
  });
  const first = await tool.execute({});
  assert.equal(first.nextBefore, 42);
  const last = await tool.execute({ before: first.nextBefore });
  assert.equal(last.nextBefore, null);
  assert.equal(last.fundingVerified, false);
  assert.equal(last.source, url + '?before=42');
  assert.match(last.preview, /999/);
  assert.deepEqual(call.mock.calls.map(c => c.arguments), [
    ['read_channel', { channel: 'task-bounties' }],
    ['read_channel', { channel: 'task-bounties', before: 42 }],
  ]);
});

test('schema excludes arbitrary tools, URLs, channels and invalid cursors', () => {
  for (const input of [{ endpoint: url }, { tool: 'post_intel' }, { channel: 'general' }, { before: 0 }, { before: '42' }, { before: 1.5 }, { before: 2 ** 53 }])
    assert.equal(tool.inputSchema.safeParse(input).success, false);
});

test('rejects an unexpected source', async t => {
  t.mock.method(Client.prototype, 'initialize', async () => {});
  t.mock.method(Client.prototype, 'readChannel', async () => ({content: [{type: 'text', text: 'Source: https://example.org/\n'}]}));
  await assert.rejects(() => tool.execute({}), /Unexpected public page source/);
});
