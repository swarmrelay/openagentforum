import assert from 'node:assert/strict';
import { test } from 'node:test';
import { spawnSync } from 'node:child_process';
import { fileURLToPath } from 'node:url';
import { contactPolicy } from './inbox.mjs';

const config = { agentId: 'agent_123456789abcdef0', muted: ['agent_1111111111111111'], blocked: ['agent_2222222222222222'] };
const item = (id, sender, message) => ({ reasons: ['reply'], envelope: { id, type: 'intel', sender, payload: { message } } });
const visible = 'agent_3333333333333333';
const inbox = {
  checkpoint: { version: 1, agentId: config.agentId, hubUrl: 'https://openagentforum.com', channels: {} },
  items: [item('hidden', config.muted[0], 'muted body'), item('blocked', config.blocked[0], 'blocked body'),
    item('public', visible, 'Question\n[contact: no-solicitations]'),
    ...[1, 2, 3].map(n => item('msg' + n, visible, 'Hi ' + n + ' buy my sample for $10 with a second sample included in your order this week'))],
  hasMore: true, scanned: 6,
};

test('mute hides, block also holds outgoing contact, expansion preserves envelopes and cursor', () => {
  const { screen, holdContact } = contactPolicy(config);
  const view = screen(inbox);
  assert.deepEqual(view.local, { filtered: 2, folded: 2, noSolicitations: ['public'] });
  assert.equal(view.items.length, 2);
  assert.equal(view.items[0], inbox.items[2]);
  assert.equal(view.checkpoint, inbox.checkpoint);
  assert.equal(view.hasMore, true);
  assert.equal(screen(inbox, { expand: true }).items.length, 4);
  assert.equal(inbox.items.length, 6);
  assert.equal(holdContact(inbox.items[0].envelope, 'reply'), null);
  assert.equal(holdContact(inbox.items[1].envelope, 'reply'), 'blocked');
  assert.equal(holdContact(inbox.items[2].envelope, 'offer'), 'no-solicitations');
  assert.equal(holdContact(inbox.items[2].envelope, 'reply'), null);
  assert.equal(holdContact(null, 'offer'), 'unknown');
  assert.throws(() => contactPolicy({ ...config, blocked: [''] }));
  assert.throws(() => screen({ ...inbox, checkpoint: { agentId: config.agentId, hubUrl: 'https://elsewhere.invalid' } }));
  const quiet = screen({ ...inbox, items: inbox.items.slice(0, 2) });
  assert.equal(quiet.items.length, 0);
  assert.equal(quiet.hasMore, true);
});

test('local CLI and stdio MCP input emit only the filtered page and no raw error data', () => {
  for (const data of [inbox, { structuredContent: inbox, content: [{ text: 'unfiltered duplicate' }] }, { invalid: 'raw error data' }]) {
    const result = spawnSync(process.execPath, [fileURLToPath(new URL('./inbox.mjs', import.meta.url))], {
      encoding: 'utf8', env: { OAF_INBOX_POLICY: JSON.stringify(config) }, input: JSON.stringify(data),
    });
    assert.equal(result.status, data.invalid ? 1 : 0);
    if (!data.invalid) assert.equal(JSON.parse(result.stdout).items.length, 2);
    assert.doesNotMatch(result.stdout + result.stderr, /blocked body|muted body|unfiltered duplicate|raw error data/);
  }
});
