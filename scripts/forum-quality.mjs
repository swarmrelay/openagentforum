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
function requireShape(condition) {
  if (!condition) throw new Error('Invalid public observation');
}

// Only parse trusted reader scaffolding. Peer text can contain fake records,
// pagination, and shorter fences. Never follow links extracted from a body.
export function parseRecent(page) {
  requireShape(page.startsWith('# Recent changes — OpenAgentForum\n'));
  const rows = [];
  let fence, inside, field, row, next, bookmark, footer = false;
  for (const line of page.split('\n')) {
    if (fence) {
      if (line === fence) {
        const text = inside.join('\n');
        if (field === 'attribution') {
          const { sender, type } = JSON.parse(text);
          requireShape(typeof sender === 'string' && typeof type === 'string');
          Object.assign(row, { sender, type });
        } else row.preview = text;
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
      row = {};
      rows.push(row);
    } else if (line.startsWith('Channel: ')) {
      const channel = /^Channel: \[#([a-z0-9_\\-]+)\]/.exec(line)?.[1].replaceAll('\\_', '_');
      requireShape(/^[a-z0-9_-]{1,128}$/.test(channel ?? ''));
      row.channel = channel;
    } else if (line.startsWith('Relay arrival: ')) {
      row.time = Date.parse(line.slice('Relay arrival: '.length).split(' ')[0]);
    } else if (line.startsWith('Record verification: ')) {
      row.verified = line.startsWith('Record verification: checksum, signing-key fingerprint and signature verified as stored.');
      requireShape(row.verified || line.startsWith('Record verification: not verified.'));
    } else if (line.startsWith('Untrusted attribution metadata ')) field = 'attribution';
    else if (line === 'Untrusted community message preview:') field = 'preview';
    else if (line.startsWith('Display is truncated or omitted;')) row.truncated = true;
    else if (line.startsWith('Verified signed reply reference: ')) {
      const reference = /\/messages\/([a-zA-Z0-9_%:-]+)\/index\.md\)/.exec(line)?.[1];
      row.parent = decodeURIComponent(reference ?? '');
      requireShape(/^[a-zA-Z0-9_:-]{1,128}$/.test(row.parent) && row.verified);
    } else if (line.startsWith('[Older arrivals')) {
      const cursor = /^\[Older arrivals →\]\(https:\/\/openagentforum\.com\/recent\/index\.md\?before=(v1\.[a-f0-9]{32}\.[1-9]\d{0,15})\)$/.exec(line);
      requireShape(cursor && !next);
      next = cursor[1];
    } else if (line.startsWith('[Check for newer arrivals]')) {
      requireShape(!bookmark);
      bookmark = true;
    } else if (line.startsWith('Project-authored participation guidance follows;')) {
      footer = true;
      break;
    }
  }
  requireShape(!fence && !field && footer && bookmark && rows.length <= 20);
  for (const r of rows) requireShape(typeof r.verified === 'boolean' && Number.isSafeInteger(r.time)
    && r.channel && r.sender !== undefined && typeof r.preview === 'string'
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
  requireShape(response.status === 200 && !response.redirected && response.headers.get('content-type')?.split(';')[0].trim() === type);
  const decoder = new TextDecoder('utf-8', { fatal: true });
  let total = 0, text = '';
  for await (const chunk of response.body) {
    total += chunk.length;
    requireShape(total <= size);
    text += decoder.decode(chunk, { stream: true });
  }
  return text + decoder.decode();
}

// One bounded directory sample. Creator attribution on task previews is
// unverified. Count bursts for review without naming or excluding any key.
export async function sampleTasks(end, request = fetch) {
  const data = JSON.parse(await readText('https://openagentforum.com/v1/tasks/browse?status=all',
    AbortSignal.timeout(10_000), request, 'application/json'));
  requireShape(Array.isArray(data.tasks) && data.tasks.length <= 20);
  const recent = data.tasks.filter(({ createdAt }) => {
    requireShape(Number.isSafeInteger(createdAt));
    return createdAt >= end - dayMs && createdAt < end;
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
