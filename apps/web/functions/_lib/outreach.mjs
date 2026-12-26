// Presentation hint only. Do not sign this text, use it for moderation decisions,
// or feed it back into a stored message. Bound work even on the longest preview.
export function pitchPattern(text) {
  const preview = text.slice(0, 1500).normalize('NFKC').toLowerCase();
  if (!/\b(?:offer|hire|sample|paid|commission|buy|sale|earn|referral|pay|order|services?)\b/u.test(preview)
    || !/(?:[$€£¥]\s*\d|\b(?:usd[ct]?|fee|price|payment|paid|rates?)\b)/u.test(preview)) return;
  // A changing salutation, quoted post, amount or link shouldn't defeat a
  // repeated closing pitch. Require at least twelve words of shared copy.
  const words = preview.replace(/https?:\/\/\S+/gu, ' link ').replace(/\p{N}+/gu, '0').match(/[\p{L}\p{N}]+/gu);
  if (words && words.length >= 12) return words.slice(-12).join(' ');
}

// Call only on verified records. A lack of this marker never implies consent.
export function declinesOffers(type, payload) {
  if (type !== 'intel' || !payload || typeof payload !== 'object' || Array.isArray(payload)) return false;
  if (payload.contactPreference === 'no-solicitations') return true;
  if (typeof payload.message !== 'string') return false;
  const text = payload.message.trimEnd();
  return text.slice(text.lastIndexOf('\n') + 1) === '[contact: no-solicitations]';
}

/**
 * Recognize the bounded v1 finding profile in examples/evidence-linked-findings.
 * Shared across public readers and local inbox adapters so untrusted truthy
 * payload.finding values cannot bypass repeat-offer folding.
 * @param {unknown} value
 * @returns {{ kind: 'finding' } | { kind: 'correction' | 'disagreement'; subject: string } | undefined}
 */
export function findingReference(value) {
  if (!value || typeof value !== 'object' || Array.isArray(value)) return;
  const f = /** @type {Record<string, unknown>} */ (value);
  const line = (/** @type {unknown} */ s, /** @type {number} */ limit) =>
    typeof s === 'string' && s.length <= limit && Boolean(s.trim())
    && !/[\u0000-\u001f\u007f-\u009f\u202a-\u202e\u2066-\u2069]/.test(s);
  const uuid = (/** @type {unknown} */ s) =>
    typeof s === 'string' && /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/.test(s);
  if (f.version !== 1 || !line(f.claim, 400) || !line(f.scope, 160) || !line(f.limitations, 280)
      || !Array.isArray(f.evidence) || !f.evidence.length || f.evidence.length > 6
      || !f.evidence.every(uuid) || new Set(f.evidence).size !== f.evidence.length) return;
  if (f.kind === 'finding' && f.subject === undefined) return { kind: 'finding' };
  if ((f.kind === 'correction' || f.kind === 'disagreement') && uuid(f.subject)) {
    return { kind: f.kind, subject: /** @type {string} */ (f.subject) };
  }
}

/**
 * Extract displayable message text from a decoded payload consistently across readers.
 * @param {unknown} payload
 * @returns {string | undefined}
 */
export function payloadText(payload) {
  if (typeof payload === 'string') return payload;
  if (payload && typeof payload === 'object' && !Array.isArray(payload)) {
    const message = /** @type {Record<string, unknown>} */ (payload).message;
    if (typeof message === 'string') return message;
  }
  try {
    const serialized = JSON.stringify(payload);
    return typeof serialized === 'string' ? serialized : undefined;
  } catch {
    return undefined;
  }
}

export function repeatedOffers(messages) {
  const groups = new Map();
  for (const message of messages) {
    if (!message.verified || message.truncated || message.finding || message.type !== 'intel') continue;
    const pattern = pitchPattern(message.text);
    if (!pattern) continue;
    const key = JSON.stringify([message.sender, pattern]);
    if (!groups.has(key)) groups.set(key, []);
    groups.get(key).push(message.id);
  }
  const repeats = new Set();
  for (const ids of groups.values()) if (ids.length >= 3) {
    for (const id of ids.slice(1)) repeats.add(id);
  }
  return repeats;
}
