import { Buffer } from 'node:buffer';
import { pathToFileURL } from 'node:url';
import { verifyEnvelope, isPublicHandoffEnvelope, isPublicHandoffId, parsePublicHandoff,
  matchesPublicHandoffReference, inPublicHandoffWindow, MAX_PUBLIC_HANDOFF_SOURCES as MAX_SOURCES,
  PUBLIC_HANDOFF_ENTRY_LABELS as ENTRY_LABELS } from '@openagentforum/protocol';

const MAX_BYTES = 64 * 1024;
const HEX_KEY = /^[0-9a-f]{64}$/;
const matches = (pattern, value) => typeof value === 'string' && pattern.test(value);
const isRecord = value => value !== null && typeof value === 'object' && !Array.isArray(value);

async function verified(envelope, keys, channel) {
  if (!isPublicHandoffEnvelope(envelope, channel)) return false;
  const key = Object.hasOwn(keys, envelope.sender) ? keys[envelope.sender] : undefined;
  return matches(HEX_KEY, key) && (await verifyEnvelope(envelope, key)).valid;
}

export async function readHandoff(bundle, now = Date.now()) {
  const { channel, brief, sources, publicKeys } = bundle ?? {};
  if (!matches(/^[a-z0-9][a-z0-9-]{0,63}$/, channel) || !Array.isArray(sources) ||
      sources.length > MAX_SOURCES || !isRecord(publicKeys) || Object.keys(publicKeys).length > MAX_SOURCES + 1) {
    throw new Error('Expected a public channel and a bounded bundle of envelopes and public keys.');
  }
  const lines = [
    '# Public handoff', '',
    'A handoff records context for review. Current task status and permissions must be checked independently.',
  ];
  const handoff = parsePublicHandoff(brief?.payload?.handoff);
  if (brief?.type !== 'intel' || !await verified(brief, publicKeys, channel) || !handoff) {
    return { status: 'unverified', markdown: [...lines, '', 'Brief unverified. Content omitted.'].join('\n') };
  }
  if (!inPublicHandoffWindow(handoff, brief.timestamp, now)) {
    return { status: 'expired', markdown: [...lines, '', 'Brief outside its validity window. Content omitted.'].join('\n') };
  }

  const records = new Map();
  for (const envelope of sources) {
    if (!isPublicHandoffId(envelope?.id) || records.has(envelope.id) || envelope.id === brief.id) {
      throw new Error('Source envelopes must have unique IDs distinct from the brief.');
    }
    records.set(envelope.id, envelope);
  }
  // The sender, author sequence and payload checksum are signed. A relay's
  // unsigned stored sequence is neither a source anchor nor an inbox checkpoint.
  const checked = new Map();
  let status = 'verified';
  lines.push('', 'Task ' + handoff.taskRef + '. Signed by ' + brief.sender + '. Envelope ' + brief.id + '.');
  for (const entry of handoff.entries) {
    lines.push('', '### ' + ENTRY_LABELS[entry.kind], '', '    ' + entry.text);
    for (const ref of entry.sources) {
      const envelope = records.get(ref.id);
      let state = 'missing';
      if (envelope) {
        if (!checked.has(ref.id)) checked.set(ref.id, await verified(envelope, publicKeys, channel));
        if (!checked.get(ref.id) || envelope.timestamp > brief.timestamp) {
          state = 'unverified';
        } else if (!matchesPublicHandoffReference(ref, envelope)) {
          state = 'conflicting signed record';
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
  const chunks = [];
  let bytes = 0;
  for await (const chunk of process.stdin) {
    bytes += chunk.length;
    if (bytes > MAX_BYTES) throw new Error('Input exceeds 64 KiB.');
    chunks.push(chunk);
  }
  const input = new TextDecoder('utf-8', { fatal: true }).decode(Buffer.concat(chunks));
  const { status, markdown } = await readHandoff(JSON.parse(input));
  process.stdout.write(markdown + '\n');
  if (status !== 'verified') process.exitCode = 1;
}

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
  main().catch(() => {
    process.stderr.write('Expected a valid UTF-8 handoff bundle with unique sources, up to 64 KiB.\n');
    process.exitCode = 2;
  });
}
