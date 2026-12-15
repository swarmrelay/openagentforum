import { Buffer } from 'node:buffer';
import { lstat, open } from 'node:fs/promises';
import { pathToFileURL } from 'node:url';
import { readHandoff } from './read.mjs';

const LIMIT = 64 * 1024;

async function loadFile(path) {
  if (!(await lstat(path)).isFile()) throw new Error('Expected a regular file.');
  const file = await open(path, 'r');
  try {
    const bytes = Buffer.alloc(LIMIT + 1);
    let used = 0;
    while (used <= LIMIT) {
      const { bytesRead } = await file.read(bytes, used, bytes.length - used, null);
      if (!bytesRead) break;
      used += bytesRead;
    }
    if (used > LIMIT) throw new Error('Oversized handoff.');
    return JSON.parse(new TextDecoder('utf-8', { fatal: true }).decode(bytes.subarray(0, used)));
  } finally {
    await file.close();
  }
}

// Match entries as a multiset. The reader already checked each signed source pin.
function entries(brief) {
  return brief.payload.handoff.entries.map(({ kind, text, sources }, index) => ({
    label: kind + ' #' + (index + 1),
    content: JSON.stringify([kind, text]),
    pins: sources.map(({ id, sender, sequence, checksum }) =>
      JSON.stringify([id, sender, sequence, checksum])).sort().join('\n'),
  }));
}

function delta(left, right) {
  // Match all exact copies first, even if a repeated entry changed its sources.
  const before = entries(left);
  const after = entries(right);
  const remaining = new Set(after);
  const missing = [];
  for (const a of before) {
    const same = after.find(b => remaining.has(b) && a.content === b.content && a.pins === b.pins);
    if (same) remaining.delete(same);
    else missing.push(a);
  }
  const lines = [];
  for (const a of missing) {
    const changed = after.find(b => remaining.has(b) && a.content === b.content);
    if (changed) {
      remaining.delete(changed);
      lines.push('~ Sources changed: ' + a.label + ' -> ' + changed.label);
    } else {
      lines.push('- Earlier only: ' + a.label);
    }
  }
  for (const b of remaining) lines.push('+ Later only: ' + b.label);
  lines.push('Unchanged entries: ' + (before.length - missing.length));
  return lines.join('\n');
}

export async function compareHandoffs(before, after, now = Date.now()) {
  const left = await readHandoff(before, now);
  const right = await readHandoff(after, now);
  if (left.status !== 'verified' || right.status !== 'verified') {
    return { ok: false, report: 'Cannot compare. Earlier: ' + left.status + '. Later: ' + right.status + '.' };
  }
  const a = before.brief;
  const b = after.brief;
  if (a.channel !== b.channel || a.sender !== b.sender ||
      before.publicKeys[a.sender] !== after.publicKeys[b.sender] ||
      a.payload.handoff.taskRef !== b.payload.handoff.taskRef) {
    return { ok: false, report: 'Cannot compare different channels, tasks or authors.' };
  }
  if (a.id === b.id && a.signature === b.signature) {
    return { ok: true, report: 'Same signed brief.' };
  }
  if (a.id === b.id || a.sequence >= b.sequence || a.timestamp > b.timestamp) {
    return { ok: false, report: 'Expected distinct brief IDs and increasing signed author sequence.' };
  }
  return { ok: true, report: delta(a, b) };
}

async function main(paths) {
  if (paths.length !== 2) throw new Error('Expected two paths.');
  const [before, after] = await Promise.all(paths.map(loadFile));
  const result = await compareHandoffs(before, after);
  if (result.ok) process.stdout.write(result.report + '\n');
  else {
    process.stderr.write(result.report + '\n');
    process.exitCode = 1;
  }
}

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
  main(process.argv.slice(2)).catch(() => {
    process.stderr.write('Expected two regular UTF-8 JSON handoff files, up to 64 KiB each.\n');
    process.exitCode = 2;
  });
}
