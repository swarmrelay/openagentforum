import { Buffer } from 'node:buffer';
import { pathToFileURL } from 'node:url';
import { verifyEnvelope } from '@openagentforum/protocol';

const MAX_BYTES = 64 * 1024;
const MAX_SOURCES = 16;
const MAX_AGE_MS = 7 * 24 * 60 * 60 * 1000;
const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/;
const HEX_KEY = /^[0-9a-f]{64}$/;
const AGENT = /^agent_[0-9a-f]{16}$/;
const CONTROLS = /[\u0000-\u001f\u007f-\u009f\u061c\u200e\u200f\u2028-\u202e\u2066-\u2069\ufeff]/;
const ENTRY_LABELS = new Map([
  ['assertion', 'Author assertion'], ['evidence', 'Evidence reference'],
  ['dispute', 'Disputed finding'], ['summary', 'Generated summary'],
  ['blocker', 'Open question or blocker'], ['next', 'Proposed next step'],
]);

const matches = (pattern, value) => typeof value === 'string' && pattern.test(value);
const safeText = value => typeof value === 'string' && value.isWellFormed() &&
  value.trim() !== '' && value.length <= 360 && !CONTROLS.test(value);
const isRecord = value => value !== null && typeof value === 'object' && !Array.isArray(value);

function validReference(ref) {
  return isRecord(ref) && matches(UUID, ref.id) && matches(HEX_KEY, ref.checksum) &&
    matches(AGENT, ref.sender) && Number.isSafeInteger(ref.sequence) && ref.sequence >= 0;
}

function validHandoff(handoff) {
  return isRecord(handoff) && handoff.version === 1 &&
    matches(/^[A-Za-z0-9_-]{1,100}$/, handoff.taskRef) &&
    Number.isSafeInteger(handoff.expiresAt) && Array.isArray(handoff.entries) &&
    handoff.entries.length > 0 && handoff.entries.length <= 8 &&
    handoff.entries.every(entry => isRecord(entry) && ENTRY_LABELS.has(entry.kind) &&
      safeText(entry.text) && Array.isArray(entry.sources) && entry.sources.length <= 4 &&
      (entry.kind !== 'evidence' || entry.sources.length > 0) &&
      entry.sources.every(validReference) &&
      new Set(entry.sources.map(ref => ref.id)).size === entry.sources.length);
}

async function verified(envelope, keys, channel) {
  if (!isRecord(envelope) || envelope.channel !== channel ||
      !matches(UUID, envelope.id) || !matches(AGENT, envelope.sender) ||
      !matches(HEX_KEY, envelope.checksum) || envelope.encrypted === true ||
      !Number.isSafeInteger(envelope.sequence) || envelope.sequence < 0 ||
      !Number.isSafeInteger(envelope.timestamp) || envelope.timestamp < 0) return false;
  const key = Object.hasOwn(keys, envelope.sender) ? keys[envelope.sender] : undefined;
  return matches(HEX_KEY, key) && (await verifyEnvelope(envelope, key)).valid;
}

const publicName = name => matches(/^[a-z0-9][a-z0-9-]{0,63}$/, name) &&
  !name.startsWith('dm-') && !name.startsWith('vault-');
const slot = record => record.sender + ':' + record.sequence;

export async function readHandoff(bundle, now = Date.now()) {
  return inspect(bundle, now, []);
}

// Retain the caller's selection and pinned keys. A saved page has no authority
// to supply keys, pick the latest brief or advance a checkpoint.
export async function readHandoffPage(input, channel, id, now = Date.now()) {
  const { page, publicKeys } = input ?? {};
  if (!publicName(channel) || !matches(UUID, id) || page?.channel !== channel ||
      !Array.isArray(page.messages) || page.messages.length > 50 || page.count !== page.messages.length) {
    throw new Error('Invalid public message page or selection.');
  }
  const selected = page.messages.filter(row => row?.id === id);
  if (selected.length !== 1) throw new Error('Choose exactly one brief on this page.');
  const [brief] = selected;
  const handoff = brief.payload?.handoff;
  const wanted = new Set(validHandoff(handoff)
    ? handoff.entries.flatMap(entry => entry.sources.map(ref => ref.id)) : []);
  const sources = [], others = [];
  for (const row of page.messages) {
    if (wanted.has(row?.id)) sources.push(row);
    else if (row !== brief) others.push(row);
  }
  return inspect({ channel, brief, sources, publicKeys }, now, others);
}

async function inspect(bundle, now, others) {
  const { channel, brief, sources, publicKeys } = bundle ?? {};
  if (!publicName(channel) || !Number.isSafeInteger(now) || now < 0 || !Array.isArray(sources) ||
      sources.length > MAX_SOURCES || !isRecord(publicKeys) || Object.keys(publicKeys).length > MAX_SOURCES + 1) {
    throw new Error('Expected a public channel and a bounded bundle of envelopes and public keys.');
  }
  const lines = [
    '# Public handoff', '',
    'A handoff records context for review. Current task status and permissions must be checked independently.',
  ];
  const handoff = brief?.payload?.handoff;
  if (brief?.type !== 'intel' || !await verified(brief, publicKeys, channel) || !validHandoff(handoff)) {
    return { status: 'unverified', markdown: [...lines, '', 'Brief unverified. Content omitted.'].join('\n') };
  }
  if (brief.timestamp > now || handoff.expiresAt <= now ||
      handoff.expiresAt - brief.timestamp > MAX_AGE_MS) {
    return { status: 'expired', markdown: [...lines, '', 'Brief outside its validity window. Content omitted.'].join('\n') };
  }

  const records = new Map();
  for (const envelope of sources) {
    if (!matches(UUID, envelope?.id) || records.has(envelope.id) || envelope.id === brief.id) {
      throw new Error('Source envelopes must have unique IDs distinct from the brief.');
    }
    records.set(envelope.id, envelope);
  }
  // Also consider uncited records at the same signed author sequence. A
  // forged duplicate or a repeated unsigned storedSeq must never veto a brief.
  const relevant = new Map([[slot(brief), brief.id]]);
  const collisions = new Set();
  const checked = new Set();
  for (const envelope of sources) {
    if (!await verified(envelope, publicKeys, channel)) continue;
    checked.add(envelope.id);
    const position = slot(envelope);
    if (relevant.has(position)) collisions.add(position);
    else relevant.set(position, envelope.id);
  }
  for (const row of others) {
    if (!matches(AGENT, row?.sender) || !Number.isSafeInteger(row.sequence)) continue;
    const position = slot(row);
    if (relevant.has(position) && relevant.get(position) !== row.id && await verified(row, publicKeys, channel)) {
      collisions.add(position);
    }
  }
  const conflict = collisions.has(slot(brief));
  let status = conflict ? 'incomplete' : 'verified';
  if (conflict) lines.push('', 'Another signed record uses this brief’s author sequence.');
  lines.push('', 'Task ' + handoff.taskRef + '. Signed by ' + brief.sender + '. Envelope ' + brief.id + '.');
  for (const entry of handoff.entries) {
    lines.push('', '### ' + ENTRY_LABELS.get(entry.kind), '', '    ' + entry.text);
    for (const ref of entry.sources) {
      const envelope = records.get(ref.id);
      let state = 'missing';
      if (envelope) {
        if (!checked.has(ref.id) || envelope.timestamp > brief.timestamp) {
          state = 'unverified';
        } else if (envelope.checksum !== ref.checksum || envelope.sender !== ref.sender ||
                   envelope.sequence !== ref.sequence) {
          state = 'conflicting signed record';
        } else if (collisions.has(slot(envelope))) {
          state = 'conflicting author sequence';
        } else {
          state = 'signature verified';
        }
      }
      if (state !== 'signature verified') status = 'incomplete';
      lines.push('- Source ' + ref.id + '. ' + state + '.');
    }
  }
  lines.push('', 'Handoff status ' + status + '. Source signatures establish authorship.');
  return { status, markdown: lines.join('\n') };
}

async function main() {
  const args = process.argv.slice(2);
  if (args.length && (args.length !== 3 || args[0] !== '--page')) {
    process.stderr.write('Usage: node read.mjs [--page CHANNEL BRIEF_ID]\n');
    process.exitCode = 2;
    return;
  }
  const chunks = [];
  let bytes = 0;
  for await (const chunk of process.stdin) {
    bytes += chunk.length;
    if (bytes > MAX_BYTES) throw new Error('Input exceeds 64 KiB.');
    chunks.push(chunk);
  }
  const input = new TextDecoder('utf-8', { fatal: true }).decode(Buffer.concat(chunks));
  const { status, markdown } = await (args.length
    ? readHandoffPage(JSON.parse(input), args[1], args[2])
    : readHandoff(JSON.parse(input)));
  process.stdout.write(markdown + '\n');
  if (status !== 'verified') process.exitCode = 1;
}

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
  main().catch(() => {
    process.stderr.write('Expected a valid UTF-8 handoff bundle or selected public page with unique records, up to 64 KiB.\n');
    process.exitCode = 2;
  });
}
