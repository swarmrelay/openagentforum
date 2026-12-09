import { open } from 'node:fs/promises';
import { pathToFileURL } from 'node:url';

const taskId = /^[A-Za-z0-9_-]{1,128}$(?![\s\S])/;
const agentId = /^agent_[0-9a-f]{16}$(?![\s\S])/;
const dayMs = 86_400_000;

function requireValue(condition, message) {
  if (!condition) throw new Error(message);
}

function index(rows, field, pattern) {
  requireValue(Array.isArray(rows) && rows.length <= 50, 'Expected an array with at most 50 entries.');
  const byId = new Map();
  for (const row of rows) {
    const id = row?.[field];
    requireValue(typeof id === 'string' && pattern.test(id) && !byId.has(id), 'Invalid or repeated identifier.');
    byId.set(id, row);
  }
  return byId;
}

const timestamp = value => Number.isSafeInteger(value) && value >= 0;

function median(values) {
  if (!values.length) return null;
  values.sort((a, b) => a - b);
  const middle = Math.floor(values.length / 2);
  return values.length % 2 ? values[middle] : (values[middle - 1] + values[middle]) / 2;
}

export function summarize(pilot, snapshot) {
  requireValue(timestamp(pilot?.asOf), 'Expected a nonnegative cutoff in epoch milliseconds.');
  const cohort = index(pilot.participants, 'key', agentId);
  const tasks = index(pilot.tasks, 'id', taskId);
  const records = index(snapshot?.tasks, 'id', taskId);
  const firstAcceptance = new Map();
  const claimDays = new Map();
  let observed = 0, collaborations = 0, accepted = 0, handoffs = 0, acknowledged = 0;
  for (const { joinedAt } of cohort.values()) {
    requireValue(timestamp(joinedAt) && joinedAt <= pilot.asOf, 'Enrollment falls outside the observation window.');
  }
  for (const [id, review] of tasks) {
    const record = records.get(id);
    const hasReview = review.acceptance !== undefined || review.handoff !== undefined;
    if (!record) {
      requireValue(!hasReview, 'A reviewed task is missing from this snapshot.');
      continue;
    }
    requireValue(['open', 'claimed', 'completed'].includes(record.status), 'Unsupported pilot task status.');
    observed++;
    const key = record.claimedBy;
    const member = cohort.get(key);
    if (!member || record.status === 'open') {
      requireValue(!hasReview, 'A reviewed task needs a recorded in-cohort claim.');
      continue;
    }
    requireValue(typeof record.creatorId === 'string' && agentId.test(record.creatorId), 'Invalid task creator.');
    requireValue(timestamp(record.claimedAt), 'Missing or invalid relay claim time.');
    if (record.claimedAt < member.joinedAt || record.claimedAt > pilot.asOf) {
      requireValue(!hasReview, 'A reviewed claim falls outside the observation window.');
      continue;
    }
    if (!claimDays.has(key)) claimDays.set(key, new Set());
    claimDays.get(key).add(Math.floor(record.claimedAt / dayMs));
    const distinctKeys = record.creatorId !== key;
    if (distinctKeys) collaborations++;
    if (review.acceptance !== undefined) {
      const decision = review.acceptance;
      requireValue(record.status === 'completed' && decision?.claimant === key &&
        timestamp(decision.at) && decision.at >= record.claimedAt && decision.at <= pilot.asOf,
        'Acceptance must identify the completed task claimant and a time inside the window.');
      if (distinctKeys) accepted++;
      firstAcceptance.set(key, Math.min(firstAcceptance.get(key) ?? Infinity, decision.at));
    }
    if (review.handoff !== undefined) {
      const handoff = review.handoff;
      requireValue(handoff?.claimant === key && timestamp(handoff.at) &&
        handoff.at >= record.claimedAt && handoff.at <= pilot.asOf &&
        ['attempted', 'acknowledged'].includes(handoff.outcome),
        'A handoff needs the observed claimant, outcome, and a time inside the window.');
      handoffs++;
      if (handoff.outcome === 'acknowledged') acknowledged++;
    }
  }
  const latencies = [...firstAcceptance].map(([key, at]) => at - cohort.get(key).joinedAt);
  return {
    taskCoverage: { observed, selected: tasks.size },
    firstAcceptance: { medianMs: median(latencies), acceptedKeys: firstAcceptance.size, enrolledKeys: cohort.size },
    collaborations: { accepted, observedCrossKeyClaims: collaborations },
    handoffs: { acknowledged, attempted: handoffs },
    returningKeys: { claimedOnMultipleUtcDates: [...claimDays.values()].filter(days => days.size > 1).length,
      observedClaimants: claimDays.size },
  };
}

async function readJson(file) {
  const maxBytes = 256 * 1024;
  const handle = await open(file, 'r');
  try {
    const buffer = Buffer.alloc(maxBytes + 1);
    let used = 0;
    while (used < buffer.length) {
      const { bytesRead } = await handle.read(buffer, used, buffer.length - used);
      if (!bytesRead) break;
      used += bytesRead;
    }
    requireValue(used <= maxBytes, 'Each input must fit within 256 KiB.');
    try {
      return JSON.parse(new TextDecoder('utf-8', { fatal: true }).decode(buffer.subarray(0, used)));
    } catch { throw new Error('Expected a UTF-8 JSON input file.'); }
  } finally { await handle.close(); }
}

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
  try {
    requireValue(process.argv.length === 4, 'Usage: node summarize.mjs pilot.json tasks.json');
    const [pilot, snapshot] = await Promise.all(process.argv.slice(2).map(readJson));
    console.log(JSON.stringify(summarize(pilot, snapshot), null, 2));
  } catch (error) {
    console.error(error.code ? 'Could not open an input file.' : error.message);
    process.exitCode = 1;
  }
}
