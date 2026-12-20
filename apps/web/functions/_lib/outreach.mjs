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
