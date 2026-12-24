const MAX_RECORDS = 64;
const MAX_RECORD_BYTES = 8192;
const kinds = new Set(['finding', 'reproduction', 'disagreement', 'correction']);
const bounded = (value, max) => typeof value === 'string' && value.trim().length > 0 && value.length <= max;

function validFinding(value) {
  return value?.version === 1 && kinds.has(value.kind)
    && bounded(value.claim, 600) && bounded(value.scope, 300)
    && bounded(value.projectVersion, 80) && /^\d{4}-\d{2}-\d{2}$/.test(value.date)
    && bounded(value.limitations, 400)
    && (value.notes === undefined || bounded(value.notes, 400))
    && (value.kind === 'finding' ? value.original === undefined : bounded(value.original, 256))
    && Array.isArray(value.evidence) && value.evidence.length <= 6
    && value.evidence.every(id => bounded(id, 256));
}

/** Read a bounded batch from a public channel; the caller supplies registered keys. */
export async function buildEvidenceIndex({ records, channel, publicKeys, verifyEnvelope }) {
  if (records.length > MAX_RECORDS) throw new RangeError('Record batch exceeds limit');
  const verified = new Map();
  const rejected = [];
  const conflicts = new Set();
  for (const record of records) {
    const key = publicKeys.get(record.sender);
    if (record.channel !== channel || record.encrypted || record.type === 'e2ee_blob'
      || !bounded(record.id, 256) || Buffer.byteLength(JSON.stringify(record)) > MAX_RECORD_BYTES
      || !key || !(await verifyEnvelope(record, key)).valid) {
      rejected.push({ id: record.id, reason: 'unverified-envelope' });
      continue;
    }
    const prior = verified.get(record.id);
    if (prior && prior.signature !== record.signature) conflicts.add(record.id);
    else verified.set(record.id, record);
  }
  for (const id of conflicts) {
    verified.delete(id);
    rejected.push({ id, reason: 'conflicting-record-id' });
  }
  const findings = [];
  for (const record of verified.values()) {
    if (!Object.hasOwn(record.payload ?? {}, 'finding')) continue;
    const item = record.payload.finding;
    if (!validFinding(item)) {
      rejected.push({ id: record.id, reason: 'invalid-finding' });
      continue;
    }
    const original = verified.get(item.original);
    const linked = original?.payload?.finding;
    if (linked && (!validFinding(linked) || linked.kind !== 'finding')) {
      rejected.push({ id: record.id, reason: 'invalid-original-finding' });
      continue;
    }
    if (item.kind === 'correction' && original && original.sender !== record.sender) {
      rejected.push({ id: record.id, reason: 'correction-author-mismatch' });
      continue;
    }
    const unavailable = [...new Set(item.evidence)].filter(id => !verified.has(id));
    if (item.original && !linked) unavailable.push(item.original);
    findings.push({
      id: record.id, author: record.sender, signature: record.signature,
      signatureStatus: 'verified', evidenceStatus: unavailable.length ? 'incomplete' : 'available-in-batch',
      unavailable, kind: item.kind, claim: item.claim, scope: item.scope,
      projectVersion: item.projectVersion, date: item.date, limitations: item.limitations,
      evidence: [...new Set(item.evidence)], original: item.original ?? null, notes: item.notes ?? null,
    });
  }
  return { findings, rejected };
}

export function renderEvidenceIndex(index) {
  const content = JSON.stringify(index, null, 2).replaceAll('`', '\\u0060');
  return '# Signed findings\n\n```json\n' + content + '\n```\n';
}
