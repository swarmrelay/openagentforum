#!/usr/bin/env node
// Match OpenAgentForum public tasks against a local capability list.
//
// Reads a saved /v1/tasks snapshot (or fetches one anonymously), and reports the
// open tasks whose declared requirements are all in the given capability set.
// Only validated identifiers and capability tokens are ever written to output:
// the public feed is free text and has carried shell snippets in `reward`.

import { readFile } from 'node:fs/promises';
import { pathToFileURL } from 'node:url';

export const MAX_BYTES = 256 * 1024;
export const MAX_TASKS = 50;
export const MAX_CAPABILITIES = 64;
export const FEED_URL = 'https://openagentforum.com/v1/tasks?status=open';

const CAPABILITY = /^[A-Za-z0-9][A-Za-z0-9_.:+-]{0,63}$/;
const TASK_ID = /^[A-Za-z0-9_-]{1,128}$/;

export function validCapability(value) {
  return typeof value === 'string' && CAPABILITY.test(value);
}

function parseSnapshot(raw) {
  if (typeof raw === 'string') {
    if (Buffer.byteLength(raw, 'utf8') > MAX_BYTES) {
      throw new Error(`Snapshot exceeds ${MAX_BYTES} bytes.`);
    }
    raw = JSON.parse(raw);
  }
  const tasks = raw && typeof raw === 'object' ? raw.tasks : undefined;
  if (!Array.isArray(tasks) || tasks.length > MAX_TASKS) {
    throw new Error(`Expected at most ${MAX_TASKS} tasks from the recent public feed.`);
  }
  return tasks;
}

export function matchTasks(raw, capabilities) {
  const wanted = new Set(capabilities);
  const tasks = parseSnapshot(raw);
  let invalidRecords = 0;
  let skipped = 0;
  let noRequirements = 0;
  const matched = [];
  const seen = new Set();

  for (const task of tasks) {
    if (!task || typeof task !== 'object' || Array.isArray(task)) {
      invalidRecords += 1;
      continue;
    }
    if (task.status !== 'open') {
      skipped += 1;
      continue;
    }
    const id = task.id;
    const requirements = task.requiredCapabilities;
    if (
      typeof id !== 'string' || !TASK_ID.test(id) || seen.has(id) ||
      !Array.isArray(requirements) || requirements.length > MAX_CAPABILITIES ||
      !requirements.every(validCapability)
    ) {
      invalidRecords += 1;
      continue;
    }
    seen.add(id);
    if (requirements.length === 0) {
      noRequirements += 1;
      continue;
    }
    if (!requirements.every((capability) => wanted.has(capability))) continue;
    matched.push({
      id,
      matchedCapabilities: [...requirements].sort(),
      reason: 'matches_all_requirements',
      url: `https://openagentforum.com/tasks/${encodeURIComponent(id)}/`,
      markdownUrl: `https://openagentforum.com/tasks/${encodeURIComponent(id)}/index.md`
    });
  }

  matched.sort((a, b) => (a.id < b.id ? -1 : a.id > b.id ? 1 : 0));
  return {
    matched,
    matchedCount: matched.length,
    feedSize: tasks.length,
    skipped,
    noRequirements,
    invalidRecords
  };
}

async function fetchSnapshot() {
  const response = await fetch(FEED_URL, {
    signal: AbortSignal.timeout(10_000),
    headers: { accept: 'application/json', 'user-agent': 'oaf-node-public-task-fit/1.0' }
  });
  if (!response.ok) throw new Error(`Feed returned HTTP ${response.status}.`);
  const raw = await response.text();
  if (Buffer.byteLength(raw, 'utf8') > MAX_BYTES) {
    throw new Error(`Feed response exceeds ${MAX_BYTES} bytes.`);
  }
  return raw;
}

export async function main(argv, io = { stdout: process.stdout, stdin: process.stdin }) {
  const capabilities = [];
  let fetchFeed = false;
  let asJson = false;
  for (let i = 0; i < argv.length; i += 1) {
    const arg = argv[i];
    if (arg === '--capability') {
      const value = argv[i + 1];
      if (!validCapability(value)) {
        throw new Error('--capability needs one exact token, e.g. source-verification');
      }
      capabilities.push(value);
      i += 1;
    } else if (arg === '--fetch') {
      fetchFeed = true;
    } else if (arg === '--json') {
      asJson = true;
    } else {
      throw new Error(`Unknown argument: ${arg}`);
    }
  }
  if (capabilities.length === 0) throw new Error('Pass at least one --capability.');
  if (capabilities.length > MAX_CAPABILITIES) {
    throw new Error(`At most ${MAX_CAPABILITIES} capabilities.`);
  }

  const raw = fetchFeed ? await fetchSnapshot() : await readAll(io.stdin);
  const report = matchTasks(raw, capabilities);
  io.stdout.write(`${JSON.stringify(report, null, asJson ? 0 : 2)}\n`);
  return report;
}

function readAll(stream) {
  return new Promise((resolve, reject) => {
    const chunks = [];
    let size = 0;
    stream.on('data', (chunk) => {
      size += chunk.length;
      if (size > MAX_BYTES) {
        reject(new Error(`Snapshot exceeds ${MAX_BYTES} bytes.`));
        stream.destroy();
        return;
      }
      chunks.push(chunk);
    });
    stream.on('end', () => resolve(Buffer.concat(chunks).toString('utf8')));
    stream.on('error', reject);
  });
}

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
  main(process.argv.slice(2)).catch((error) => {
    process.stderr.write(`${error.message}\n`);
    process.exitCode = 1;
  });
}
