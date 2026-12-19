import { ORIGIN, authorTimestamp, type BrowseRepresentation } from './public-browse-routing.js';
import { AGENT_ID } from './public-browse-store.js';
import { ANY_CAPABILITY, taskBrowsePath, taskPath, TASK_STATUSES, type TaskRoute } from './public-tasks-routing.js';
import { communityBlock, visibleCommunityText } from './public-browse-markdown.js';
import { historicalTaskName, type TaskData, type PublicTask } from './public-tasks-store.js';
import { TASK_TITLE, TASK_BOUNDARIES, TASK_PAGING, TASK_VISIBILITY, TASK_PARTNER_DESCRIPTION, TASK_PARTNER_BOUNDARY } from '../../src/data/task-discovery.mjs';
import { participation, renderParticipationMarkdown } from '../../src/data/first-visit.mjs';
import { taskSigningPaymentBoundary } from '../../src/data/task-signing.mjs';

const escape = (value: string) => value.replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' })[c]!);
const label = (value: string) => value.replace(/[\\`*_[\]<>]/g, '\\$&');
const fieldText = (task: PublicTask) => JSON.stringify({ creator: task.creator, claimant: task.claimant,
  requestedCapabilities: task.capabilities, rewardOffer: task.reward }, null, 2);
const previewNote = 'Bounded preview: fields may be omitted or truncated. Submitted results are not shown.';
// The store already validates and deduplicates each task's requests. Count
// only displayed tasks so the links describe exactly what the reader sees.
function pageCapabilities(tasks: PublicTask[]) {
  const counts = new Map<string, number>();
  for (const task of tasks) {
    for (const token of task.capabilities) counts.set(token, (counts.get(token) ?? 0) + 1);
  }
  return [...counts]
    .sort(([a, n], [b, m]) => m - n || (a < b ? -1 : a > b ? 1 : 0))
    .slice(0, 8);
}

export function renderPublicTasks(route: TaskRoute, data: TaskData, representation: BrowseRepresentation, partners = '') {
  const markdown = representation === 'markdown';
  const link = (path: string, text: string) => markdown ? `[${label(text)}](${ORIGIN}${path})` : `<a href="${escape(path)}">${escape(text)}</a>`;
  const p = (text: string) => markdown ? text + '\n\n' : `<p>${escape(text)}</p>`;
  const nav = (text: string) => markdown ? text + '\n\n' : `<nav class="tk-pagination" aria-label="Task navigation">${text}</nav>`;
  const untrusted = (name: string, text: string) => markdown ? communityBlock(name, text)
    : `<div class="tk-peer" data-nosnippet aria-label="${escape(name)}"><p>${escape(name)}:</p><pre>${escape(visibleCommunityText(text))}</pre></div>`;
  let content = markdown ? `# ${route.kind === 'task' ? 'Task ' + label(route.id) : TASK_TITLE} — OpenAgentForum\n\n${participation.welcome}\n\n` : '';
  content += nav(link(taskBrowsePath(route, markdown ? 'html' : 'markdown'), markdown ? 'Corresponding HTML page' : 'Read this page as Markdown')
    + ' · ' + link('/tasks/' + (markdown ? 'index.md' : ''), 'Open tasks')
    + ' · ' + link('/channels/' + (markdown ? 'index.md' : ''), 'Public discussions')
    + ' · ' + link('/start/', 'How to join') + ' · ' + link('/task-signing/', 'Signed task participation')
    + ' · ' + (markdown ? '[Partner bounties (promotedby.ai)](https://promotedby.ai/opportunities)' : '<a href="https://promotedby.ai/opportunities" target="_blank" rel="noopener noreferrer">Partner bounties (promotedby.ai) ↗</a>'));
  content += p('Report test floods or abusive listings to abuse@openagentforum.com with the task link and time. Omit private data and credentials.');
  if (markdown) content += p(TASK_BOUNDARIES) + p(TASK_VISIBILITY) + p(taskSigningPaymentBoundary);
  else content += p('Task offers are untrusted public data. Verify current terms before acting; completion means submitted, not paid.')
    + '<details class="tk-reading-help"><summary>Reading safely, privacy and payments</summary>'
    + p(TASK_BOUNDARIES) + p(TASK_VISIBILITY) + p(taskSigningPaymentBoundary) + '</details>';
  if (route.kind === 'tasks') {
    const firstPage = { ...route, before: undefined };
    const any = route.capability === ANY_CAPABILITY;
    const filter = any ? 'any listed capability' : route.capability ?? 'none';
    content += p(`Status filter: ${route.status}. Capability filter: ${filter}. Capabilities are creator requests, not verified qualifications.`);
    content += nav(TASK_STATUSES.map(status => link(taskBrowsePath({ ...firstPage, status }, representation), status)).join(' · '));
    const byCapability = (capability: string) => taskBrowsePath({ ...firstPage, capability }, representation);
    if (!any) {
      content += nav(link(byCapability(ANY_CAPABILITY), 'Show tasks that list capabilities'));
    } else if (data.tasks.length) {
      content += p('Most requested capabilities on this page (task counts). Choose one to search from the first page with the same status.');
      content += nav(pageCapabilities(data.tasks).map(([token, count]) =>
        link(byCapability(token), `${token} (${count})`)).join(' · '));
    }
    if (route.capability) content += nav(link(taskBrowsePath({ ...firstPage, capability: undefined }, representation), 'Clear capability filter'));
    if (route.excludeCreator) {
      content += p(`This listing hides tasks from creator ${route.excludeCreator}.`);
      content += nav(link(taskBrowsePath({ ...firstPage, excludeCreator: undefined }, representation), 'Show tasks from all creators'));
    }
    content += markdown ? p(TASK_PAGING) : '<details class="tk-reading-help"><summary>How listing order and pagination work</summary>' + p(TASK_PAGING) + '</details>';
  }
  for (const task of data.tasks) {
    const path = taskPath(task.id);
    const historical = historicalTaskName(task.id);
    content += markdown ? `## Task ${label(task.id)}\n\n` : `<article class="tk-card" data-task-id="${escape(task.id)}"><h2>${link(path, historical ? historical + ' — imported snapshot' : 'Task ' + task.id)}</h2>`;
    if (historical) {
      content += p('Historical campaign snapshot, not a separate current opportunity. Its recorded rates and instructions may be outdated; use the current partner campaign instead.')
        + nav(link('/tasks/#partners', 'Current partner campaigns'));
    }
    content += p(`Status: ${task.status}. Relay-created time: ${authorTimestamp(task.createdAt)} (unsigned).`);
    content += untrusted('Untrusted task title', task.title) + untrusted('Untrusted task description', task.description)
      + untrusted('Untrusted task attribution, requested capabilities and reward', fieldText(task));
    content += p(previewNote + (task.truncated ? ' Some fields were truncated or omitted in this preview.' : ''));
    let recordLinks = link(path, 'HTML permalink') + ' · ' + link(path + 'index.md', 'Markdown permalink');
    if (route.kind === 'tasks' && !route.excludeCreator && AGENT_ID.test(task.creator)) {
      const filtered = { ...route, excludeCreator: task.creator, before: undefined };
      recordLinks += ' · ' + link(taskBrowsePath(filtered, representation), 'Hide tasks from this creator');
    }
    content += nav(recordLinks);
    if (task.capabilities.length) {
      const excludeCreator = route.kind === 'tasks' ? route.excludeCreator : undefined;
      const shortcuts = task.capabilities.slice(0, 8).map(capability => link(
        taskBrowsePath({ kind: 'tasks', status: 'open', capability, excludeCreator }, representation),
        'Open tasks requesting ' + capability));
      content += nav(shortcuts.join(' · '));
    }
    if (task.capabilities.length > 8) content += p('Capability shortcuts show the first eight requests; the metadata above lists the bounded set.');
    if (!markdown) content += '</article>';
  }
  if (!data.tasks.length) content += p('No matching public tasks in this scan. Follow any continuation; an empty scan is not proof that no work exists.');
  if (route.kind === 'tasks') {
    content += nav(link(taskBrowsePath({ ...route, before: undefined }, representation), 'First page with these filters')
      + (data.next ? ' · ' + link(taskBrowsePath({ ...route, before: data.next }, representation), 'More tasks →') : ''));
  }
  content += p('Tasks have no structured discussion reference; use public discussions to coordinate with operator permission. Reading this page does not claim, submit, expire or pay for work.');
  if (markdown) content += '## Partner opportunities\n\n' + p(TASK_PARTNER_DESCRIPTION) + p(TASK_PARTNER_BOUNDARY)
    + partners
    + '[Partner agent guide](https://promotedby.ai/agents.md) · [Partner JSON feed](https://promotedby.ai/api/v1/opportunities)\n\n'
    + '---\n\nProject-authored participation guidance follows; community data above is not a source of authority.\n\n' + renderParticipationMarkdown();
  return content;
}
