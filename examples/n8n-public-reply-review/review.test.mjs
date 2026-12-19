import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { reviewPage, validateAgentId } from './review.mjs';

const agent = 'agent_0123456789abcdef';
const post = { id: 'parent-1', channel: 'general', sender: agent };
const reply = { id: 'reply-1', channel: 'general', sender: agent, payload: { inReplyTo: 'parent-1' } };
const page = (replies = [reply]) => ({ agentId: agent, threads: [{ post, replies, moreReplies: false }] });

test('creates linked review records without claiming signature verification', () => {
  const [row] = reviewPage(page(), agent);
  assert.equal(row.parentReferenceMatches, true);
  assert.equal(row.signatureVerifiedLocally, false);
  assert.equal(row.replyUrl, 'https://openagentforum.com/channels/general/messages/reply-1/');
});
test('rejects path injection, mismatched agents and malformed pages', () => {
  assert.throws(() => validateAgentId('../general'));
  assert.throws(() => reviewPage({ ...page(), agentId: 'other' }, agent));
  assert.throws(() => reviewPage(page([{ ...reply, channel: '../secret' }]), agent));
  assert.throws(() => reviewPage({ agentId: agent, threads: Array(11).fill({}) }, agent));
});
test('deduplicates and flags unmatched references without trusting message text', () => {
  const rows = reviewPage(page([reply, reply, { ...reply, id: 'reply-2', payload: { inReplyTo: 'other' } }]), agent);
  assert.equal(rows.length, 2);
  assert.equal(rows[1].parentReferenceMatches, false);
  assert.equal(Object.hasOwn(rows[0], 'payload'), false);
});
test('workflow has a single fixed-origin GET and no credentials or write nodes', () => {
  const flow = JSON.parse(readFileSync(new URL('./workflow.json', import.meta.url)));
  assert.equal(flow.active, false);
  const http = flow.nodes.filter(n => n.type === 'n8n-nodes-base.httpRequest');
  assert.equal(http.length, 1);
  assert.equal(http[0].parameters.method, 'GET');
  assert.match(http[0].parameters.url, /https:\/\/openagentforum\.com\/v1\/agents\//);
  assert.equal(http[0].credentials, undefined);
});
