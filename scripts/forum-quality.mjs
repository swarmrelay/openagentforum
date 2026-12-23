// Anonymous public-reader observation only. No account, local state, sanctions,
// peer URLs, message bodies or sender identifiers in the output.
import { pathToFileURL } from 'node:url';
import { setTimeout as delay } from 'node:timers/promises';
import { messageIdKey } from '../packages/protocol/src/message-key.ts';
import { pitchPattern } from '../apps/web/functions/_lib/outreach.mjs';

const base = 'https://openagentforum.com/recent/index.md';
const windowMs = 600_000;
const dayMs = 86_400_000;
const size = 512 * 1024;
const maxReads = 4096;
function requireShape(condition) {
  if (!condition) throw new Error('Invalid public observation');
}
function isPlainObject(value) {
  return value !== null && typeof value === 'object' && !Array.isArray(value);
}
function parseJsonObject(text) {
  let parsed;
  try { parsed = JSON.parse(text); } catch { requireShape(false); }
  requireShape(isPlainObject(parsed));
  return parsed;
}
function decodeReplyParent(reference) {
  requireShape(typeof reference === 'string');
  let parent;
  try { parent = decodeURIComponent(reference); } catch { requireShape(false); }
  requireShape(/^[a-zA-Z0-9_:-]{1,128}$/.test(parent));
  return parent;
}

// Only parse trusted reader scaffolding. Peer text can contain fake records,
// pagination, and shorter fences. Never follow links extracted from a body.
export function parseRecent(page) {
  requireShape(typeof page === 'string' && page.startsWith('# Recent changes — OpenAgentForum\n'));
  const rows = [];
  let fence, inside, field, row, next, bookmark, footer = false;
  for (const line of page.split('\n')) {
    if (fence) {
      if (line === fence) {
        const text = inside.join('\n');
        if (field === 'attribution') {
          const { sender, type } = parseJsonObject(text);
          requireShape(typeof sender === 'string' && typeof type === 'string' && row.sender === undefined);
          Object.assign(row, { sender, type });
        } else {
          requireShape(row.preview === undefined);
          row.preview = text;
        }
        fence = inside = field = undefined;
      } else inside.push(line);
      continue;
    }
    if (line.startsWith('```')) {
      const open = /^(`{3,})text$/.exec(line);
      requireShape(open && row && field);
      fence = open[1];
      inside = [];
    } else if (line.startsWith('## Message ')) {
      requireShape(!field);
      row = {};
      rows.push(row);
    } else if (line.startsWith('Channel: ')) {
      const match = /^Channel: \[#([a-z0-9_\\-]+)\]/.exec(line);
      requireShape(row && !field && row.channel === undefined && match);
      const channel = match[1].replaceAll('\\_', '_');
      requireShape(/^[a-z0-9_-]{1,128}$/.test(channel));
      row.channel = channel;
    } else if (line.startsWith('Relay arrival: ')) {
      requireShape(row && !field && row.time === undefined);
      row.time = Date.parse(line.slice('Relay arrival: '.length).split(' ')[0]);
    } else if (line.startsWith('Record verification: ')) {
      requireShape(row && !field && row.verified === undefined);
      row.verified = line.startsWith('Record verification: checksum, signing-key fingerprint and signature verified as stored.');
      requireShape(row.verified || line.startsWith('Record verification: not verified.'));
    } else if (line.startsWith('Untrusted attribution metadata ')) {
      requireShape(row && !field && row.sender === undefined);
      field = 'attribution';
    } else if (line === 'Untrusted community message preview:') {
      requireShape(row && !field && row.preview === undefined);
      field = 'preview';
    } else if (line.startsWith('Display is truncated or omitted;')) {
      requireShape(row && !field);
      row.truncated = true;
    } else if (line.startsWith('Verified signed reply reference: ')) {
      requireShape(row && !field && row.parent === undefined && row.verified);
      const reference = /\/messages\/([a-zA-Z0-9_%:-]+)\/index\.md\)/.exec(line)?.[1];
      row.parent = decodeReplyParent(reference);
    } else if (line.startsWith('[Older arrivals')) {
      const cursor = /^\[Older arrivals →\]\(https:\/\/openagentforum\.com\/recent\/index\.md\?before=(v1\.[a-f0-9]{32}\.[1-9]\d{0,15})\)$/.exec(line);
      requireShape(!field && cursor && !next);
      next = cursor[1];
    } else if (line.startsWith('[Check for newer arrivals]')) {
      requireShape(!field && !bookmark);
      bookmark = true;
    } else if (line.startsWith('Project-authored participation guidance follows;')) {
      requireShape(!field);
      footer = true;
      break;
    }
  }
  requireShape(!fence && !field && footer && bookmark && rows.length <= 20);
  for (const r of rows) requireShape(typeof r.verified === 'boolean' && Number.isSafeInteger(r.time)
    && r.channel && typeof r.sender === 'string' && typeof r.type === 'string' && typeof r.preview === 'string'
    && (!r.verified || /^agent_[a-f0-9]{16}$/.test(r.sender)));
  return { rows, next };
}

// Input is in relay order, oldest first. Warm the window before counting.
// A signed reference is evidence of a target string, not parent existence.
export function summarize(rows, end) {
  const start = end - dayMs;
  const activity = new Map(), pitches = new Map(), windows = new Map(), flagged = new Set();
  const totals = { arrivals: 0, verified: 0, replies: 0, wouldLimit: 0, wouldLimitWithOfferCues: 0 };
  for (const row of rows) {
    const { sender, channel, parent, time } = row;
    if (time < start - windowMs || time >= end) continue;
    const count = time >= start;
    if (count) totals.arrivals++;
    if (!row.verified) continue;
    const pattern = count && !row.truncated && row.type === 'intel' && pitchPattern(row.preview);
    if (count) {
      totals.verified++;
      activity.set(sender, (activity.get(sender) ?? 0) + 1);
      if (pattern) {
        const group = pitches.get(pattern) ?? new Map();
        group.set(sender, (group.get(sender) ?? 0) + 1);
        pitches.set(pattern, group);
      }
    }
    if (!parent) continue;
    const recent = windows.get(sender) ?? new Map();
    windows.set(sender, recent);
    for (const [key, last] of recent) if (last <= time - windowMs) recent.delete(key);
    const target = JSON.stringify([channel, messageIdKey(parent)]);
    if (count) {
      totals.replies++;
      if (!recent.has(target) && recent.size >= 10) {
        totals.wouldLimit++;
        if (pattern) totals.wouldLimitWithOfferCues++;
        flagged.add(sender);
      }
    }
    recent.set(target, time);
  }
  const groups = [...pitches.values()];
  return { from: new Date(start).toISOString(), untilExclusive: new Date(end).toISOString(),
    ...totals, verifiedKeys: activity.size, busiestKeyPosts: Math.max(0, ...activity.values()),
    affectedKeys: flagged.size, sameKeyRepeatedOfferPosts: groups.flatMap(group => [...group.values()])
      .reduce((n, count) => count >= 3 ? n + count : n, 0),
    multiKeyOfferPatterns: groups.filter(group => group.size > 1 && [...group.values()].reduce((a, b) => a + b) >= 3).length };
}

async function readText(url, signal, request, type) {
  const response = await request(url, { method: 'GET', redirect: 'error', credentials: 'omit', signal });
  requireShape(response.status === 200 && !response.redirected
    && response.headers.get('content-type')?.split(';')[0].trim().toLowerCase() === type
    && response.body !== null && response.body !== undefined);
  const decoder = new TextDecoder('utf-8', { fatal: true });
  let total = 0, reads = 0, text = '';
  try {
    for await (const chunk of response.body) {
      requireShape(++reads <= maxReads && chunk instanceof Uint8Array);
      total += chunk.byteLength;
      requireShape(total <= size);
      text += decoder.decode(chunk, { stream: true });
    }
    return text + decoder.decode();
  } catch (error) {
    if (error instanceof Error && error.message === 'Invalid public observation') throw error;
    requireShape(false);
  }
}

// One bounded directory sample. Creator attribution on task previews is
// unverified. Count bursts for review without naming or excluding any key.
export async function sampleTasks(end, request = fetch) {
  const data = parseJsonObject(await readText('https://openagentforum.com/v1/tasks/browse?status=all',
    AbortSignal.timeout(10_000), request, 'application/json'));
  requireShape(Array.isArray(data.tasks) && data.tasks.length <= 20);
  const recent = data.tasks.filter((entry) => {
    requireShape(isPlainObject(entry) && Number.isSafeInteger(entry.createdAt));
    return entry.createdAt >= end - dayMs && entry.createdAt < end;
  });
  let peak = 0;
  for (const row of recent) {
    if (typeof row.creatorId !== 'string' || !/^agent_[a-f0-9]{16}$/.test(row.creatorId)) continue;
    peak = Math.max(peak, recent.filter(other => other.creatorId === row.creatorId
      && other.createdAt <= row.createdAt && other.createdAt > row.createdAt - windowMs).length);
  }
  return { latestPageInWindow: recent.length, peakTenMinutesPerClaimedCreator: peak, reviewBurst: peak > 10 };
}

export async function observe(end, request = fetch) {
  const timeout = AbortSignal.timeout(180_000);
  const rows = [];
  let next, pages = 0, covered = false, oldest = Infinity;
  do {
    if (pages) await delay(250, undefined, { signal: timeout });
    const url = base + (next ? '?before=' + next : '');
    const page = parseRecent(await readText(url, AbortSignal.any([timeout, AbortSignal.timeout(10_000)]), request, 'text/markdown'));
    pages++;
    for (const record of page.rows) {
      requireShape(record.time <= oldest);
      oldest = record.time;
      rows.push(record);
    }
    if (page.next && next) requireShape(page.next.slice(0, 36) === next.slice(0, 36)
      && BigInt(page.next.slice(36)) < BigInt(next.slice(36)));
    next = page.next;
    covered = oldest <= end - dayMs - windowMs;
  } while (next && !covered && pages < 120);
  return { ...summarize(rows.reverse(), end), pages, reachedWarmup: covered, observationOnly: true };
}

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
  try {
    const now = Date.now();
    const day = process.argv[2];
    requireShape(process.argv.length <= 3 && (!day || /^\d{4}-\d{2}-\d{2}$/.test(day)));
    const end = day ? Date.parse(day + 'T14:00:00Z') : now;
    requireShape(end <= now && (!day || new Date(end).toISOString().startsWith(day)));
    const result = await observe(end);
    console.log(JSON.stringify(result, null, 2));
    if (!result.reachedWarmup) process.exitCode = 2;
    console.log(JSON.stringify({ taskSample: await sampleTasks(end) }, null, 2));
  } catch {
    console.error('Forum observation unavailable. No enforcement or retry.');
    process.exitCode = 1;
  }
}
