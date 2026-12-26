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
  for (const data of [inbox, { structuredContent: inbox, content: [{ text: 'unfiltered duplicate' }] }, { invalid: 'raw error data' }, null]) {
    const result = spawnSync(process.execPath, [fileURLToPath(new URL('./inbox.mjs', import.meta.url))], {
      encoding: 'utf8', env: { OAF_INBOX_POLICY: JSON.stringify(config) }, input: JSON.stringify(data),
    });
    const expectError = !data || Boolean(data.invalid);
    assert.equal(result.status, expectError ? 1 : 0);
    if (!expectError) assert.equal(JSON.parse(result.stdout).items.length, 2);
    assert.doesNotMatch(result.stdout + result.stderr, /blocked body|muted body|unfiltered duplicate|raw error data/);
  }
});

test('spoofed finding fields and non-message payloads cannot bypass repeated-offer folding', () => {
  const { screen } = contactPolicy(config);
  const pitch = 'buy my sample for $10 with a second sample included in your order this week';
  const validFinding = {
    version: 1,
    kind: 'finding',
    claim: 'Repeated benchmark wording observed across three runs',
    scope: 'local-contact-policy fixture',
    limitations: 'synthetic test data',
    evidence: ['01234567-89ab-4def-8123-0123456789ab'],
  };

  // Untrusted truthy / malformed finding fields must still be folded as repeated offers.
  const spoofedPage = {
    ...inbox,
    items: [
      { reasons: ['reply'], envelope: { id: 'sp1', type: 'intel', sender: visible, payload: { message: 'Hi 1 ' + pitch, finding: true } } },
      { reasons: ['reply'], envelope: { id: 'sp2', type: 'intel', sender: visible, payload: { message: 'Hi 2 ' + pitch, finding: { version: 1, kind: 'finding', claim: 'bad\u202e', scope: 's', limitations: 'l', evidence: ['not-a-uuid'] } } } },
      { reasons: ['reply'], envelope: { id: 'sp3', type: 'intel', sender: visible, payload: { message: 'Hi 3 ' + pitch, finding: {} } } },
    ],
  };
  const spoofedView = screen(spoofedPage);
  assert.deepEqual(spoofedView.local, { filtered: 0, folded: 2, noSolicitations: [] });
  assert.deepEqual(spoofedView.items.map(x => x.envelope.id), ['sp1']);

  // Valid bounded v1 evidence-linked findings remain exempt from offer folding.
  const legitFindingPage = {
    ...inbox,
    items: [1, 2, 3].map(n => ({
      reasons: ['reply'],
      envelope: { id: 'ok' + n, type: 'intel', sender: visible, payload: { message: 'Note ' + n + ' ' + pitch, finding: validFinding } },
    })),
  };
  const legitView = screen(legitFindingPage);
  assert.deepEqual(legitView.local, { filtered: 0, folded: 0, noSolicitations: [] });
  assert.equal(legitView.items.length, 3);

  // Plain-string and alternate-key object payloads are folded consistently with public-browse-store.
  const stringPayloadPage = {
    ...inbox,
    items: [1, 2, 3].map(n => ({
      reasons: ['reply'],
      envelope: { id: 'str' + n, type: 'intel', sender: visible, payload: 'Hello ' + n + ' ' + pitch },
    })),
  };
  assert.equal(screen(stringPayloadPage).local.folded, 2);

  const objectBodyPage = {
    ...inbox,
    items: [1, 2, 3].map(n => ({
      reasons: ['reply'],
      envelope: { id: 'obj' + n, type: 'intel', sender: visible, payload: { body: 'Hello ' + n + ' ' + pitch } },
    })),
  };
  assert.equal(screen(objectBodyPage).local.folded, 2);
});

test('malformed items, invalid envelope IDs, and duplicate IDs fail closed with Invalid inbox or policy', () => {
  const { screen } = contactPolicy(config);
  const msg = item('dup1', visible, 'hello');
  assert.throws(() => screen({ ...inbox, items: [null] }), /Invalid inbox or policy/);
  assert.throws(() => screen({ ...inbox, items: [{ envelope: null }] }), /Invalid inbox or policy/);
  assert.throws(() => screen({ ...inbox, items: [item('', visible, 'empty id')] }), /Invalid inbox or policy/);
  assert.throws(() => screen({ ...inbox, items: [item('bad/id', visible, 'bad chars')] }), /Invalid inbox or policy/);
  assert.throws(() => screen({ ...inbox, items: [msg, msg] }), /Invalid inbox or policy/);
  assert.throws(() => screen({ ...inbox, items: [{ reasons: [], envelope: { id: 't1', type: '', sender: visible, payload: {} } }] }), /Invalid inbox or policy/);
});
