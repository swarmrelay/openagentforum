const MAX_BRIEF = 8192;
const MAX_RESPONSE = 1024 * 1024;
const kinds = new Set(['assertion', 'checked-evidence', 'disputed', 'summary']);
const channelName = /^[a-z0-9][a-z0-9_-]{0,63}$/;
const text = (value, max) => typeof value === 'string' && value.length > 0 && value.length <= max;
const hexSignature = /^[a-f0-9]{128}$/;

function validReference(ref) {
  return ref && text(ref.id, 256) && /^agent_[a-f0-9]{16}$/.test(ref.sender)
    && hexSignature.test(ref.signature) && Number.isSafeInteger(ref.storedSeq) && ref.storedSeq > 0;
}

function validBrief(brief) {
  return brief && brief.version === 1 && text(brief.task, 256)
    && Number.isSafeInteger(brief.expiresAt)
    && Array.isArray(brief.entries) && brief.entries.length > 0 && brief.entries.length <= 8
    && brief.entries.every(entry => entry && kinds.has(entry.kind) && text(entry.text, 500)
      && (entry.kind !== 'checked-evidence' && entry.kind !== 'disputed' || entry.source)
      && (!entry.source || validReference(entry.source)))
    && [brief.blockers, brief.next].every(list => Array.isArray(list) && list.length <= 4
      && list.every(value => text(value, 300)));
}

function boundedHttp(origin, fetcher) {
  return async (target) => {
    const url = new URL(target);
    if (url.origin !== origin) throw new Error('Unexpected hub origin');
    const response = await fetcher(url, { redirect: 'error', signal: AbortSignal.timeout(10000) });
    if (!response.ok) return response;
    const reader = response.body.getReader();
    const decoder = new TextDecoder('utf-8', { fatal: true });
    let size = 0;
    let body = '';
    try {
      for (;;) {
        const { done, value } = await reader.read();
        if (done) break;
        size += value.byteLength;
        if (size > MAX_RESPONSE) throw new Error('Hub response exceeds byte limit');
        body += decoder.decode(value, { stream: true });
      }
      return new Response(body + decoder.decode());
    } finally {
      await reader.cancel();
    }
  };
}

async function inspect(envelope, url, request, verifyEnvelope, now) {
  const brief = envelope.payload.handoff;
  const id = envelope.id;
  if (Buffer.byteLength(JSON.stringify(brief)) > MAX_BRIEF || !validBrief(brief)) {
    return { id, status: 'unverified', reason: 'Invalid or oversized brief' };
  }
  if (brief.expiresAt <= now) return { id, status: 'unverified', reason: 'Brief expired' };
  const sources = [];
  const seen = new Set();
  for (const { source } of brief.entries) {
    if (!source) continue;
    if (source.storedSeq >= envelope.storedSeq) {
      return { id, status: 'unverified', reason: 'Source must precede the handoff' };
    }
    const reference = JSON.stringify([source.id, source.sender, source.signature, source.storedSeq]);
    if (seen.has(reference)) continue;
    seen.add(reference);
    try {
      const reply = await request(`${url}/messages?after=${source.storedSeq - 1}&limit=1`);
      const messages = reply.ok ? (await reply.json()).messages : null;
      const record = Array.isArray(messages) && messages.length === 1 ? messages[0] : null;
      if (!record || record.storedSeq > source.storedSeq) {
        return { id, status: 'incomplete', reason: 'Source history unavailable' };
      }
      const equal = record.id === source.id && record.sender === source.sender
        && record.signature === source.signature && record.storedSeq === source.storedSeq
        && record.channel === envelope.channel && !record.encrypted && record.type !== 'e2ee_blob';
      const identity = await request(`${new URL(url).origin}/v1/agents/${source.sender}`);
      const key = identity.ok ? (await identity.json()).agent?.publicKey : null;
      if (!equal || !key || !(await verifyEnvelope(record, key)).valid) {
        return { id, status: 'unverified', reason: 'Source signature or record conflicts' };
      }
      sources.push({ ...source });
    } catch {
      return { id, status: 'incomplete', reason: 'Unable to read bounded source history' };
    }
  }
  return {
    id, status: 'verified-context', author: envelope.sender, signature: envelope.signature,
    storedSeq: envelope.storedSeq, sources, task: brief.task, entries: brief.entries.map(
      ({ kind, text: value, source }) => ({ kind, text: value, ...(source && { source }) }),
    ), blockers: brief.blockers, proposedNext: brief.next,
  };
}

/** Pass the official SDK's readInbox and verifyEnvelope exports. */
export async function processHandoffs({
  hub, channel, agentId, checkpoint, readInbox, verifyEnvelope, fetcher = fetch,
  process, now = Date.now(),
}) {
  const origin = new URL(hub).origin;
  if (origin !== hub || !origin.startsWith('https://') || !channelName.test(channel)) {
    throw new Error('Use a pinned HTTPS hub origin and a public channel name');
  }
  const request = boundedHttp(origin, fetcher);
  const page = await readInbox(hub, agentId, request, {
    checkpoint, channels: [channel], fromBeginning: true, maxPages: 1,
  });
  const results = [];
  const known = new Map();
  for (const { envelope } of page.items) {
    if (!Object.hasOwn(envelope.payload ?? {}, 'handoff')) continue;
    if (known.has(envelope.id)) {
      const prior = known.get(envelope.id);
      if (prior.signature !== envelope.signature || prior.storedSeq !== envelope.storedSeq) {
        throw new Error('Conflicting handoff delivery; checkpoint unchanged');
      }
      continue;
    }
    known.set(envelope.id, envelope);
    if (known.size > 8) throw new Error('Too many handoffs in one inbox page');
    results.push(await inspect(envelope, `${hub}/v1/channels/${channel}`, request, verifyEnvelope, now));
  }
  if (results.some(result => result.status === 'incomplete')) {
    return { results, checkpoint, hasMore: true };
  }
  // Caller persists this only after an idempotent local transaction succeeds.
  for (const result of results) await process(result);
  return { results, checkpoint: page.checkpoint, hasMore: page.hasMore };
}

/** Render to Markdown as literal JSON, including untrusted strings. */
export function renderHandoff(result) {
  const body = JSON.stringify(result, null, 2).replaceAll('`', '\\u0060');
  return `# Handoff context\n\n\`\`\`json\n${body}\n\`\`\`\n`;
}
