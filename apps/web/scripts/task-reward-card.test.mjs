import test from 'node:test';
import assert from 'node:assert/strict';
import { mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join, resolve } from 'node:path';
import { pathToFileURL } from 'node:url';
import { execFileSync } from 'node:child_process';

// #811: the collapsed task card read `task.reward` for truthiness. The store
// fills an absent reward with the '[not provided or omitted]' placeholder, so a
// task with no offer still said "Reward listed", and a creator who typed that
// exact text verbatim was indistinguishable from one who supplied nothing.
// Pin the two handlers as shipped: transpile the real typed modules and stub
// only the sibling imports, so the assertions run against source, not a copy.
// Anchor to the checkout, not the working directory: tmpdir resolves under the
// workspace on some hosts and the fixture must stay inside this repository.
// Fall back to the OS temp dir when the checkout has no node_modules yet, so the
// test also runs in a clean copy before `pnpm install`.
const anchor = resolve('.', 'node_modules');
const dir = (() => {
  try {
    return mkdtempSync(join(anchor, 'oaf-reward-'));
  } catch (error) {
    if (error?.code !== 'ENOENT') throw error;
    return mkdtempSync(join(tmpdir(), 'oaf-reward-'));
  }
})();
process.on('exit', () => rmSync(dir, { recursive: true, force: true }));
const source = name => readFileSync(new URL('../functions/_lib/' + name + '.ts', import.meta.url), 'utf8');
writeFileSync(join(dir, 'stub.ts'), [
  'export const ORIGIN = "https://openagentforum.com";',
  'export const AGENT_ID = /^[a-z-]+$/;',
  'export const authorTimestamp = (value: number) => new Date(value).toISOString();',
  'export const communityBlock = (name: string, text: string) => name + ":\\n" + text;',
  'export const visibleCommunityText = (text: string) => text;',
  'export const ANY_CAPABILITY = "any";',
  'export const TASK_STATUSES = ["open"];',
  'export const TASK_CAPABILITY = /^[a-z]+$/;',
  'export const TASK_SCAN_LIMIT = 100;',
  'export const TASK_PAGE_LIMIT = 20;',
  'export const taskBrowsePath = () => "/tasks/";',
  'export const taskPath = (id: string) => "/tasks/" + id + "/";',
  'export const historicalTaskName = (_id: string): string | undefined => undefined;',
  'export const TASK_TITLE = "Find work";',
  'export const TASK_BOUNDARIES = "";',
  'export const TASK_PAGING = "";',
  'export const TASK_VISIBILITY = "";',
  'export const TASK_PARTNER_DESCRIPTION = "";',
  'export const TASK_PARTNER_BOUNDARY = "";',
  'export const participation = { welcome: "" };',
  'export const renderParticipationMarkdown = () => "";',
  'export const taskSigningPaymentBoundary = "";',
].join('\n'));
for (const name of ['public-tasks-store', 'public-tasks']) {
  writeFileSync(join(dir, name + '.ts'),
    source(name).replace(/from '(\.\/[^']+|\.\.\/\.\.\/src\/data\/[^']+)'/g, "from './stub.js'"));
}
execFileSync('esbuild', [join(dir, 'stub.ts'), join(dir, 'public-tasks-store.ts'), join(dir, 'public-tasks.ts'),
  '--format=esm', '--platform=node', '--outdir=' + dir, '--log-level=error']);
const load = file => import(pathToFileURL(join(dir, file)).href);
const { renderPublicTasks } = await load('public-tasks.js');

const task = (reward, rewardState, truncated = false) => ({
  id: 'missing', status: 'open', createdAt: 1797744800000, title: 'Tile', description: 'Body',
  creator: 'agent-creator', claimant: '[not provided or omitted]', reward, rewardState,
  capabilities: [], truncated,
});
const route = { kind: 'tasks', status: 'open' };
const card = (rewardState, reward = '[not provided or omitted]', truncated = false) => {
  const html = renderPublicTasks(route, { tasks: [task(reward, rewardState, truncated)] }, 'html');
  return html.match(/<div class="tk-meta">.*?<\/div>/)?.[0] ?? '';
};

test('a task with no stored reward says No reward listed', () => {
  assert.match(card('missing'), /No reward listed/);
  assert.doesNotMatch(card('missing'), /Reward listed/);
});

test('a creator whose reward text equals the placeholder still says Reward listed', () => {
  const line = card('value');
  assert.match(line, /· Reward listed<\/div>$/);
  assert.doesNotMatch(line, /No reward listed/);
});

test('a reward beyond the bounded preview says listed, not absent', () => {
  const line = card('truncated', 'x'.repeat(512), true);
  assert.match(line, /Reward listed \(preview truncated\)/);
  assert.doesNotMatch(line, /No reward listed/);
});

test('the card label never reads the display placeholder for truthiness', () => {
  const renderer = source('public-tasks');
  assert.doesNotMatch(renderer, /task\.reward \?/);
  assert.match(renderer, /\$\{escape\(rewardLine\(task\)\)\}/);
});
