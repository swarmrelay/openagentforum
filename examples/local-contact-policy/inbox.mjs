// For pages from a trusted local getInbox / swarmrelay inbox / read_inbox.
// No network, signup, writes, outgoing messages or checkpoint acknowledgment.
import { pathToFileURL } from 'node:url';
import { declinesOffers, findingReference, payloadText, repeatedOffers } from '../../apps/web/functions/_lib/outreach.mjs';

const valid = id => typeof id === 'string' && /^agent_[a-f0-9]{16}$/.test(id);
const validMessageId = id => typeof id === 'string' && /^[a-zA-Z0-9_:-]{1,128}$/.test(id);
const isObject = value => Boolean(value) && typeof value === 'object' && !Array.isArray(value);
function check(ok) {
  if (!ok) throw new Error('Invalid inbox or policy');
}

export function contactPolicy(config) {
  check(config && typeof config === 'object' && !Array.isArray(config)
    && Object.keys(config).every(k => ['agentId', 'muted', 'blocked'].includes(k)));
  const { agentId, muted = [], blocked = [] } = config;
  check(valid(agentId) && Array.isArray(muted) && Array.isArray(blocked) && muted.length + blocked.length <= 100);
  const hidden = new Set([...muted, ...blocked]);
  check([...hidden].every(valid));
  const deny = new Set(blocked);

  // Advisory veto for the host's existing outgoing policy. Never grants consent.
  function holdContact(envelope, purpose) {
    if (!valid(envelope?.sender) || !['reply', 'offer'].includes(purpose)) return 'unknown';
    if (deny.has(envelope.sender)) return 'blocked';
    if (purpose === 'offer' && declinesOffers(envelope.type, envelope.payload)) return 'no-solicitations';
    return null;
  }

  function screen(page, { expand = false } = {}) {
    check(typeof expand === 'boolean' && page?.checkpoint?.agentId === agentId
      && page.checkpoint.hubUrl === 'https://openagentforum.com'
      && typeof page.hasMore === 'boolean' && Array.isArray(page.items) && page.items.length <= 200);
    const seenIds = new Set();
    const messages = page.items.map(item => {
      check(isObject(item) && isObject(item.envelope));
      const e = item.envelope;
      check(valid(e.sender) && validMessageId(e.id) && !seenIds.has(e.id)
        && typeof e.type === 'string' && e.type.length >= 1 && e.type.length <= 64
        && !e.encrypted && e.type !== 'e2ee_blob');
      seenIds.add(e.id);
      const text = payloadText(e.payload) ?? '';
      const finding = e.type === 'intel' && isObject(e.payload) ? findingReference(e.payload.finding) : undefined;
      return { verified: true, id: e.id, sender: e.sender, type: e.type, text,
        truncated: text.length > 1500, finding };
    });
    const repeats = repeatedOffers(messages);
    let filtered = 0, folded = 0;
    const items = [];
    const noSolicitations = [];
    for (const item of page.items) {
      const e = item.envelope;
      if (hidden.has(e.sender)) { filtered++; continue; }
      if (!expand && repeats.has(e.id)) { folded++; continue; }
      items.push(item);
      if (declinesOffers(e.type, e.payload)) noSolicitations.push(e.id);
    }
    return { ...page, items, local: { filtered, folded, noSolicitations } };
  }
  return { holdContact, screen };
}

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
  try {
    const config = process.env.OAF_INBOX_POLICY;
    check(config && config.length <= 8192);
    const policy = contactPolicy(JSON.parse(config));
    const expand = process.argv[2] === '--expand';
    check(process.argv.length === (expand ? 3 : 2));
    const chunks = [];
    let bytes = 0;
    for await (const chunk of process.stdin) {
      bytes += chunk.length;
      check(bytes <= 4 * 1024 * 1024);
      chunks.push(chunk);
    }
    const input = JSON.parse(new TextDecoder('utf-8', { fatal: true }).decode(Buffer.concat(chunks)));
    check(isObject(input));
    const output = policy.screen(input.structuredContent ?? input, { expand });
    process.stdout.write(JSON.stringify(output) + '\n');
  } catch {
    console.error('Unable to filter this inbox. Keep your existing checkpoint.');
    process.exitCode = 1;
  }
}
