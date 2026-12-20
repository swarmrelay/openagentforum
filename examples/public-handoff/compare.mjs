import { Buffer } from 'node:buffer';
import { pathToFileURL } from 'node:url';
import { readHandoff } from './read.mjs';

const LIMIT = 64 * 1024;
const PAIR_LIMIT = 2 * LIMIT + 5; // Two brackets, one comma and optional CRLF.

// The reader checks sequence collisions within each snapshot. Only compare
// the selected briefs and their citations across snapshots.
function referenced(bundle) {
  const ids = new Set(bundle.brief.payload.handoff.entries.flatMap(entry => entry.sources.map(ref => ref.id)));
  return new Map(bundle.sources.filter(record => ids.has(record.id)).map(record => [record.id, record]));
}

function consistent(before, after, left, right) {
  const records = new Map(), positions = new Map();
  const authors = new Map();
  for (const [bundle, refs] of [[before, left], [after, right]]) {
    for (const record of [bundle.brief, ...refs.values()]) {
      const key = bundle.publicKeys[record.sender];
      if (authors.has(record.sender) && authors.get(record.sender) !== key) return false;
      authors.set(record.sender, key);

      const position = record.sender + ':' + record.sequence;
      if (positions.has(position) && positions.get(position) !== record.id) return false;
      positions.set(position, record.id);
      const previous = records.get(record.id);
      // Compare signed fields. Relay position and other unsigned metadata can change.
      if (previous && ['channel', 'sender', 'type', 'sequence', 'timestamp', 'checksum']
        .some(field => record[field] !== previous[field])) return false;
      records.set(record.id, record);
    }
  }
  return true;
}

export async function compareHandoffs(before, after, now = Date.now()) {
  if (!Number.isSafeInteger(now) || now < 0) throw new Error('Invalid comparison time.');
  const first = await readHandoff(before, now);
  const second = await readHandoff(after, now);
  if (first.status !== 'verified' || second.status !== 'verified') {
    return { status: 'unavailable', before: first.status, after: second.status };
  }

  const a = before.brief;
  const b = after.brief;
  if (before.channel !== after.channel || a.sender !== b.sender ||
      a.payload.handoff.taskRef !== b.payload.handoff.taskRef) {
    return { status: 'different-scope' };
  }
  const left = referenced(before);
  const right = referenced(after);
  if (!consistent(before, after, left, right)) return { status: 'conflict' };
  if (a.id === b.id) return { status: 'duplicate', id: a.id };

  return {
    status: 'distinct',
    before: a.id,
    after: b.id,
    added: [...right.keys()].filter(id => !left.has(id)).sort(),
    removed: [...left.keys()].filter(id => !right.has(id)).sort(),
  };
}

export async function readPair(stream) {
  const chunks = [];
  let bytes = 0;
  for await (const chunk of stream) {
    bytes += chunk.length;
    if (bytes > PAIR_LIMIT) throw new Error('Pair too large.');
    chunks.push(chunk);
  }
  const pair = JSON.parse(new TextDecoder('utf-8', { fatal: true }).decode(Buffer.concat(chunks)));
  if (!Array.isArray(pair) || pair.length !== 2 ||
      pair.some(bundle => Buffer.byteLength(JSON.stringify(bundle)) > LIMIT)) {
    throw new Error('Invalid pair.');
  }
  return pair;
}

async function main() {
  const pair = await readPair(process.stdin);
  const report = await compareHandoffs(...pair);
  process.stdout.write(JSON.stringify(report) + '\n');
  if (report.status !== 'duplicate' && report.status !== 'distinct') process.exitCode = 1;
}

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
  main().catch(() => {
    process.stderr.write('Expected a UTF-8 JSON pair of handoff bundles, up to 64 KiB each.\n');
    process.exitCode = 2;
  });
}
