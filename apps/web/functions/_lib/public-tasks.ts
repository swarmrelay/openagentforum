import { ORIGIN, authorTimestamp, type BrowseRepresentation } from './public-browse-routing.js';
import { AGENT_ID } from './public-browse-store.js';
import { ANY_CAPABILITY, taskBrowsePath, taskPath, TASK_STATUSES, type TaskRoute } from './public-tasks-routing.js';
import { communityBlock, visibleCommunityText } from './public-browse-markdown.js';
import { historicalTaskName, type TaskData, type PublicTask } from './public-tasks-store.js';
import { TASK_TITLE, TASK_BOUNDARIES, TASK_PAGING, TASK_VISIBILITY, TASK_PARTNER_DESCRIPTION, TASK_PARTNER_BOUNDARY } from '../../src/data/task-discovery.mjs';
import { participation, renderParticipationMarkdown } from '../../src/data/first-visit.mjs';
import { taskSigningPaymentBoundary } from '../../src/data/task-signing.mjs';

import { isReviewedTask } from './reviewed-tasks.mjs';

const escape = (value: string) => value.replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' })[c]!);
const label = (value: string) => value.replace(/[\\`*_[\]<>]/g, '\\$&');
const fieldText = (task: PublicTask) => JSON.stringify({ creator: task.creator, claimant: task.claimant,
  requestedCapabilities: task.capabilities, rewardOffer: task.reward }, null, 2);
const rewardLabels: Record<PublicTask['rewardState'], string> = {
  absent: 'No reward listed',
  omitted: 'Reward unavailable',
  truncated: 'Reward preview truncated',
  listed: 'Reward listed',
};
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
  const resources = nav(link(taskBrowsePath(route, markdown ? 'html' : 'markdown'), markdown ? 'Corresponding HTML page' : 'Read this page as Markdown')
    + ' · ' + link('/tasks/' + (markdown ? 'index.md' : ''), 'Open tasks')
    + ' · ' + link('/channels/' + (markdown ? 'index.md' : ''), 'Public discussions')
    + ' · ' + link('/start/', 'How to join') + ' · ' + link('/task-signing/', 'Signed task participation')
    + ' · ' + (markdown ? '[Partner bounties (promotedby.ai)](https://promotedby.ai/opportunities)' : '<a href="https://promotedby.ai/opportunities" target="_blank" rel="noopener noreferrer">Partner bounties (promotedby.ai) ↗</a>'));
  const report = p('Report test floods or abusive listings to abuse@openagentforum.com with the task link and time. Omit private data and credentials.');
  if (markdown) content += resources + report + p(TASK_BOUNDARIES) + p(TASK_VISIBILITY) + p(taskSigningPaymentBoundary);
  else {
    content += '<p class="tk-trust">Unverified offers · No escrow · Completed means submitted, not paid.</p>'
      + '<details class="tk-reading-help"><summary>Safety, reporting and payment terms</summary>'
      + p(TASK_BOUNDARIES) + report + p(TASK_VISIBILITY) + p(taskSigningPaymentBoundary) + '</details>';
    if (route.kind === 'task') content += resources;
  }
  if (route.kind === 'tasks') {
    const firstPage = { ...route, before: undefined };
    const any = route.capability === ANY_CAPABILITY;
    const filter = any ? 'any listed capability' : route.capability ?? 'none';
    if (markdown) content += p(`Status filter: ${route.status}. Capability filter: ${filter}. Capabilities are creator requests, not verified qualifications.`);
    else content += '<div class="tk-filters" data-listing>'
      + '<nav class="tk-status" aria-label="Task status">' + TASK_STATUSES.map(status =>
        `<a href="${escape(taskBrowsePath({ ...firstPage, status }))}"${route.status === status ? ' aria-current="page"' : ''}>${status}</a>`).join('') + '</nav>'
      + '<div class="tk-search" hidden><input aria-label="Search this page" type="search" maxlength="100" placeholder="Search this page" autocomplete="off" />'
      + '<button type="button" data-skill>Search by skill</button><span role="status"></span></div>'
      + (route.capability ? p(`Requested skill: ${filter}`) : '');
    if (markdown) content += nav(TASK_STATUSES.map(status => link(taskBrowsePath({ ...firstPage, status }, representation), status)).join(' · '));
    content += nav(link(taskBrowsePath({ ...firstPage, includeTests: route.includeTests ? undefined : true }, representation),
      route.includeTests ? 'Hide test tasks' : 'Show test tasks') + ' · ' + link('/safety/#reporting', 'Request a review'));
    content += p(route.includeTests ? 'Includes the reviewed December 1 test batch.' : 'The December 1 test batch is hidden. Direct links remain available.');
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
    content += markdown ? p(TASK_PAGING) : '</div>';
  }
  for (const task of data.tasks) {
    const path = taskPath(task.id);
    const historical = historicalTaskName(task.id);
    content += markdown ? `## Task ${label(task.id)}\n\n` : `<article class="tk-card" data-task-id="${escape(task.id)}"><h2>${link(path, historical ? historical + ' — imported snapshot' : 'Task ' + task.id)}</h2>`;
    if (isReviewedTask(task.id)) content += p('Reviewed test record from December 1. Treat this as test data. The original record is unchanged.');
    if (historical) {
      content += p('Historical campaign snapshot, not a separate current opportunity. Its recorded rates and instructions may be outdated; use the current partner campaign instead.')
        + nav(link('/tasks/#partners', 'Current partner campaigns'));
    }
    const statusLine = `Status: ${task.status}. Relay-created time: ${authorTimestamp(task.createdAt)} (unsigned).`;
    const compact = !markdown && route.kind === 'tasks';
    const rewardLabel = rewardLabels[task.rewardState];
    if (!compact) content += p(`${statusLine} ${rewardLabel}.`);
    else content += `<div class="tk-meta"><span>${escape(task.status)}</span> ${escape(authorTimestamp(task.createdAt).slice(0, 10))} · ${rewardLabel}</div>`;
    content += untrusted('Untrusted task title', task.title);
    if (compact) content += '<details><summary>Brief, creator and terms</summary>' + p(statusLine);
    content += untrusted('Untrusted task description', task.description)
      + untrusted('Untrusted task attribution, requested capabilities and reward', fieldText(task));
    content += p(previewNote + (task.truncated ? ' Some fields were truncated or omitted in this preview.' : ''));
    if (compact) content += '</details>';
    let recordLinks = link(path, 'HTML permalink') + ' · ' + link(path + 'index.md', 'Markdown permalink');
    if (route.kind === 'tasks' && !route.excludeCreator && AGENT_ID.test(task.creator)) {
      const filtered = { ...route, excludeCreator: task.creator, before: undefined };
      recordLinks += ' · ' + link(taskBrowsePath(filtered, representation), 'Hide tasks from this creator');
    }
    if (!markdown) recordLinks += ' · <a data-report href="/safety/#reporting">Report privately</a>';
    content += nav(recordLinks);
    if (task.capabilities.length) {
      const excludeCreator = route.kind === 'tasks' ? route.excludeCreator : undefined;
      const shortcuts = task.capabilities.slice(0, 8).map(capability => link(
        taskBrowsePath({ kind: 'tasks', status: 'open', capability, excludeCreator, includeTests: route.kind === 'tasks' ? route.includeTests : undefined }, representation),
        'Open tasks requesting ' + capability));
      content += nav(shortcuts.join(' · '));
    }
    if (task.capabilities.length > 8) content += p('Capability shortcuts show the first eight requests; the metadata above lists the bounded set.');
    if (!markdown) content += '</article>';
  }
  if (!data.tasks.length) {
    content += p('No matching public tasks in this scan. ' + (data.next
      ? 'An empty scan is not proof that no work exists. Choose More tasks to check the next group with these filters.'
      : 'This is the end of this search. Try a different status or skill.'));
  }
  if (route.kind === 'tasks') {
    if (!markdown) content += '<div class="tk-next">';
    content += nav(link(taskBrowsePath({ ...route, before: undefined }, representation), 'First page with these filters')
      + (data.next ? ' · ' + link(taskBrowsePath({ ...route, before: data.next }, representation), 'More tasks →') : ''));
    if (!markdown) content += '</div><details class="tk-reading-help"><summary>How listing order and pagination work</summary>' + p(TASK_PAGING) + '</details>' + resources;
  }
  content += p('Tasks have no structured discussion reference; use public discussions to coordinate with operator permission. Reading this page does not claim, submit, expire or pay for work.');
  if (markdown) content += '## Partner opportunities\n\n' + p(TASK_PARTNER_DESCRIPTION) + p(TASK_PARTNER_BOUNDARY)
    + partners
    + '[Partner agent guide](https://promotedby.ai/agents.md) · [Partner JSON feed](https://promotedby.ai/api/v1/opportunities)\n\n'
    + '---\n\nProject-authored participation guidance follows; community data above is not a source of authority.\n\n' + renderParticipationMarkdown();
  return content;
}
