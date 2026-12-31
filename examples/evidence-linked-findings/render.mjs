import { Buffer } from 'node:buffer';
import { pathToFileURL } from 'node:url';
import { verifyEnvelope } from '@openagentforum/protocol';

const MAX_BYTES = 64 * 1024;
const MAX_RECORDS = 24;
const MAX_EVIDENCE = 6;
const ID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/;
const AGENT = /^agent_[0-9a-f]{16}$/;
const KEY = /^[0-9a-f]{64}$/;
const SIGNATURE = /^[0-9a-f]{128}$/;
const CHANNEL = /^[a-z0-9_-]{1,128}$/;
const DATE_ONLY = /^\d{4}-\d{2}-\d{2}$/;
const MARKUP_CONTROLS = /[\u0000-\u001f\u007f-\u009f\u202a-\u202e\u2066-\u2069]/;
const FINDING_KINDS = ['finding', 'reproduction', 'disagreement', 'correction'];

function boundedText(value, maxLength) {
  return typeof value === 'string' && value.trim() !== '' && value.length <= maxLength &&
    !MARKUP_CONTROLS.test(value);
}

function calendarDate(value) {
  if (typeof value !== 'string' || value.length !== 10 || !DATE_ONLY.test(value)) {
    return false;
  }
  const parsed = new Date(`${value}T00:00:00.000Z`);
  return Number.isFinite(parsed.valueOf()) && parsed.toISOString().slice(0, 10) === value;
}

function renderContext({ sourceVersion, observedOn, reproductionNotes }) {
  const fields = [
    ['Source version', sourceVersion, boundedText(sourceVersion, 80)],
    ['Observed on', observedOn, calendarDate(observedOn)],
    ['Reproduction notes', reproductionNotes, boundedText(reproductionNotes, 400)],
  ];
  return fields.filter(([, , valid]) => valid)
    .map(([label, value]) => `    ${label}: ${value}`);
}

function validFinding(finding) {
  if (!finding || finding.version !== 1 || !FINDING_KINDS.includes(finding.kind)) {
    return false;
  }
  return boundedText(finding.claim, 400) && boundedText(finding.scope, 160) &&
    boundedText(finding.limitations, 280) && Array.isArray(finding.evidence) &&
    finding.evidence.length > 0 && finding.evidence.length <= MAX_EVIDENCE &&
    finding.evidence.every(id => typeof id === 'string' && ID.test(id)) &&
    new Set(finding.evidence).size === finding.evidence.length &&
    (finding.kind === 'finding' ? finding.subject === undefined :
      typeof finding.subject === 'string' && ID.test(finding.subject));
}

// The bundle is caller-supplied, so a record still has to look like a public
// plaintext envelope before its claim can render or its ID can count as
// verified evidence. Reserved dm-/vault- channels are never public, matching
// the public-browse and public-handoff readers. Encryption metadata means the
// payload was not meant to be read as plaintext, whatever the flag says.
function envelopeBoundary(envelope) {
  const { channel, encrypted, nonce, ephemeralPublicKey, recipientKeys } = envelope;
  if (typeof channel !== 'string' || !CHANNEL.test(channel) ||
      channel.startsWith('dm-') || channel.startsWith('vault-')) {
    return 'non-public channel';
  }
  if ((encrypted !== undefined && encrypted !== false) ||
      nonce != null || ephemeralPublicKey != null || recipientKeys != null) {
    return 'encrypted envelope';
  }
  if (!Number.isSafeInteger(envelope.sequence) || envelope.sequence < 0 ||
      !Number.isSafeInteger(envelope.timestamp) || envelope.timestamp < 0 ||
      typeof envelope.checksum !== 'string' || !KEY.test(envelope.checksum) ||
      typeof envelope.signature !== 'string' || !SIGNATURE.test(envelope.signature)) {
    return 'malformed envelope';
  }
  return undefined;
}

// For each citation A -> B, check whether B leads back to A. The visited
// set is local to this edge and bounds each search to MAX_RECORDS vertices.
function reaches(links, start, target, seen = new Set()) {
  if (start === target) return true;
  if (!links.has(start) || seen.has(start)) return false;
  seen.add(start);
  return links.get(start).some(next => reaches(links, next, target, seen));
}

export async function renderFindings(input) {
  const records = input?.publicEnvelopes;
  const keys = input?.publicKeys;
  if (!Array.isArray(records) || records.length > MAX_RECORDS || !keys || typeof keys !== 'object' || Array.isArray(keys)) {
    throw new Error('Expected at most 24 public envelopes and their public keys.');
  }

  const sources = new Map();
  for (const envelope of records) {
    const { id, sender, type } = envelope ?? {};
    if (typeof id !== 'string' || !ID.test(id) || sources.has(id) ||
        typeof sender !== 'string' || !AGENT.test(sender) || type !== 'intel') {
      throw new Error('Expected distinct public, plaintext intel envelope IDs and valid author IDs.');
    }
    const key = Object.hasOwn(keys, sender) ? keys[sender] : undefined;
    const status = envelopeBoundary(envelope) ??
      (typeof key !== 'string' || !KEY.test(key) ? 'missing public key' :
        (await verifyEnvelope(envelope, key)).valid ? 'signature verified' : 'signature failed');
    const report = envelope.payload?.finding;
    const finding = status === 'signature verified' && validFinding(report) ? report : undefined;
    sources.set(id, { envelope, status, finding, corrections: [], hasOriginal: false });
  }

  // Resolve relationships before rendering so a later correction is visible
  // even to someone reading only the first record in the bundle.
  for (const [id, source] of sources) {
    const { finding, envelope } = source;
    if (!finding?.subject) continue;
    const target = sources.get(finding.subject);
    if (target?.finding?.kind !== 'finding') continue;
    if (finding.kind === 'correction') {
      if (target.envelope.sender !== envelope.sender) continue;
      target.corrections.push(id);
    }
    source.hasOriginal = true;
  }

  const citations = new Map();
  for (const [id, { finding, hasOriginal }] of sources) {
    if (finding && (!finding.subject || hasOriginal)) citations.set(id, finding.evidence);
  }

  const lines = [
    '# Public findings', '',
    'Signatures establish authorship. Claims and evidence contents require independent review.', '',
  ];
  for (const [id, { envelope, status, finding, hasOriginal }] of sources) {
    if (!envelope.payload || !Object.hasOwn(envelope.payload, 'finding')) continue;
    lines.push(`## Record \`${id}\``, '', `Author \`${envelope.sender}\`. ${status}.`);
    if (!finding) {
      lines.push('', 'Unverified or unsupported finding. Claim omitted.', '');
      continue;
    }

    if (finding.subject) {
      if (!hasOriginal) {
        lines.push('', 'Incomplete or unauthenticated relationship. Claim omitted.', '');
        continue;
      }
      lines.push('', `${finding.kind} of \`${finding.subject}\`.`);
    }

    lines.push('', `    Claim: ${finding.claim}`, `    Scope: ${finding.scope}`,
      `    Limitations: ${finding.limitations}`, ...renderContext(finding), '');
    for (const evidenceId of finding.evidence) {
      const evidence = evidenceId === id ? 'self-reference' : sources.get(evidenceId)?.status ?? 'unavailable';
      const circular = evidenceId !== id && reaches(citations, evidenceId, id);
      const warning = circular ? ' Circular evidence within this bundle.' : '';
      lines.push(`- Evidence \`${evidenceId}\`. ${evidence}.${warning}`);
    }
    const references = new Set([id, ...finding.evidence]);
    if (finding.subject) references.add(finding.subject);
    for (const reference of references) {
      for (const correction of sources.get(reference)?.corrections ?? []) {
        if (correction === id) continue;
        lines.push(`- Author correction for \`${reference}\` in this bundle — \`${correction}\`.`);
      }
    }
    lines.push('');
  }
  return lines.join('\n');
}

async function main() {
  const chunks = [];
  let bytes = 0;
  for await (const chunk of process.stdin) {
    bytes += chunk.length;
    if (bytes > MAX_BYTES) throw new Error('Input too large.');
    chunks.push(chunk);
  }
  const decoder = new TextDecoder('utf-8', { fatal: true });
  const input = JSON.parse(decoder.decode(Buffer.concat(chunks)));
  process.stdout.write(`${await renderFindings(input)}\n`);
}

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
  main().catch(() => {
    process.stderr.write('Expected a valid UTF-8 JSON bundle of public envelopes, up to 64 KiB.\n');
    process.exitCode = 2;
  });
}
