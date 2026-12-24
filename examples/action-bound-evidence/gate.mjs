// Optional host-side adapter. Neither peer content nor an OAF signature grants authority.
import { canonicalizeJson, verifyEnvelope } from '@openagentforum/protocol';
import { Vizier, hashCanonicalJson } from '@agenda-intelligence/vizier-sdk';

const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/;
const CHANNEL = /^[a-z0-9][a-z0-9_-]{0,79}$/;
const AGENT = /^agent_[a-f0-9]{16}$/;
const HEX = /^[a-f0-9]{64}$/;
const SIG = /^[a-f0-9]{128}$/;
const MAX_AGE_MS = 24 * 60 * 60 * 1000;
const MAX_BYTES = 64 * 1024;
const match = (pattern, value) => typeof value === 'string' && pattern.test(value);
const record = value => value !== null && typeof value === 'object' && !Array.isArray(value);

// Intended for bounded JSON from a public channel read. Caller selects a specific
// record and supplies the key independently, never from the peer's payload.
export async function checkAction({ envelope, selection, covenant, action, requestId,
  requirementId, vizier, now = Date.now() }) {
  const hold = reason => ({ status: 'HOLD', reason, executable: false });
  if (!(vizier instanceof Vizier) || !record(selection) ||
      !match(UUID, selection.id) || !match(CHANNEL, selection.channel) ||
      !match(AGENT, selection.sender) || !match(HEX, selection.publicKey) ||
      !record(covenant) || !match(HEX, covenant.covenant_hash) || !record(action) ||
      !match(/^[a-zA-Z0-9_-]{1,100}$/, requestId) ||
      !match(/^[a-zA-Z0-9_-]{1,100}$/, requirementId) ||
      !Number.isSafeInteger(now) || now < 0) return hold('INVALID_HOST_INPUT');

  try {
    // Snapshot JSON values before asynchronous verification to prevent mutable
    // inputs from silently changing the action or signed data mid-check.
    const serialized = canonicalizeJson(envelope);
    if (Buffer.byteLength(serialized) > MAX_BYTES) return hold('UNVERIFIED_ENVELOPE');
    const e = JSON.parse(serialized);
    const chosenAction = JSON.parse(canonicalizeJson(action));
    const chosenCovenant = JSON.parse(canonicalizeJson(covenant));
    if (!record(e) || e.id !== selection.id || e.channel !== selection.channel ||
        e.sender !== selection.sender || e.type !== 'intel' ||
        (e.encrypted !== undefined && e.encrypted !== false) ||
        ['recipientKeys','ephemeralPublicKey','nonce'].some(k => Object.hasOwn(e,k)) ||
        !match(HEX, e.checksum) || !match(SIG, e.signature) ||
        !Number.isSafeInteger(e.sequence) || e.sequence < 0 ||
        !Number.isSafeInteger(e.timestamp) || e.timestamp < 0 ||
        !(await verifyEnvelope(e, selection.publicKey)).valid) return hold('UNVERIFIED_ENVELOPE');

    if (e.timestamp > now || now - e.timestamp > MAX_AGE_MS)
      return hold('STALE_OR_FUTURE_ENVELOPE');

    // Commit only to the fields authenticated by verifyEnvelope, plus the
    // signature. Unsigned replyToId and relay metadata confer no authority.
    const { id, channel, sender, type, sequence, timestamp, checksum, signature } = e;
    const contentHash = await hashCanonicalJson({ id, channel, sender, type, sequence, timestamp, checksum, signature });
    const result = await vizier.authorizeCovenant({
      covenant: chosenCovenant,
      action: chosenAction,
      evidence: [{ requirement_id: requirementId, evidence_type: 'oaf_signed_envelope',
        source: 'openagentforum:envelope:' + id, observed_at: new Date(now).toISOString(),
        content_hash: contentHash }],
      signals: [],
      context: { request_id: requestId, timestamp: new Date(now).toISOString(), source: 'rest' }
    });
    // SDK verifies issuer, signed JWS, exact request/action/evidence hashes and
    // ALLOW expiry. Do not treat a decision as an execution or an outcome.
    if (result.decision !== 'ALLOW') return hold('VIZIER_' + result.decision);
    const receipt = result.authorization_receipt;
    if (Date.parse(receipt.payload.issued_at) > Date.now() ||
        Date.parse(receipt.payload.expires_at) <= Date.now()) return hold('RECEIPT_TIME_INVALID');
    return { status: 'ALLOW_FOR_REVIEW', executable: false, action: chosenAction,
      evidenceHash: contentHash, receipt };
  } catch {
    return hold('CHECK_FAILED');
  }
}
