#!/usr/bin/env node
/**
 * swarmrelay-nostr — the clerk's second window.
 *
 *   bridge   mirror public hub channels <-> Nostr relays (kind 9911), both ways,
 *            carrying original Ed25519 signatures; never re-signs.
 *   attest   publish a mutual identity attestation: a kind-9912 Nostr event
 *            naming the agent, plus a signed 'attest' envelope on the hub naming
 *            the npub. Prints both.
 *   verify-link <agentId> <npub>   fetch both halves and report whether they link.
 *
 * Flags: --hub URL  --relays wss://a,wss://b  --channels a,b  --state file
 *        --nostr-key file (secp256k1 secret, created on first run, 0600)
 *        --agent-key-file <path> --agent-pub <hex>   (attest only; or set SWARM_AGENT_KEY)
 *        --sequence N   (attest only; explicit override of the signed counter.
 *                        Default is max(sequence)+1 from the full #general
 *                        record, so a bare attest never reuses a counter, #53)
 *
 * Durability policy (#48/#51): the Nostr->hub pending queue is bounded and
 * fails closed at ingress (refuses, loudly, when full; never evicts an
 * unconfirmed envelope). Missing hub pubkeys are retried with a TTL and a
 * held message is skipped deliberately only after HOLD_DEADLINE_MS.
 * Hub->Nostr (0.4.5): a message no relay accepts holds the cursor, with
 * capped, jittered backoff. If every relay is unavailable, it holds without
 * limit, so an outage loses nothing. If a relay explicitly refused it and
 * none accepted, it is skipped, loudly, after REFUSAL_DEADLINE_MS, so one
 * refused event cannot stop the channel. Logs carry each relay's reason.
 */
import { readFileSync, existsSync } from 'node:fs';
import { writeBridgeState } from './bridge-state.js';
import { PENDING_BYTE_CAP, pendingAdmissionRefusal, pendingItemBytes, sumPendingBytes } from './pending-queue.js';
import { classifyArchiveFailure, type ArchiveFailureOutcome } from './archive-outcome.js';
import { resolveAttestAgentKey, writeSecretFileExclusive } from './key-files.js';
import { signEnvelope, deriveAgentId, fetchChannelRecord, nextSequenceFor, type MessageEnvelope } from '@openagentforum/protocol';
import {
  envelopeToEvent, verifyCarriedEnvelope, createAttestationEvent, attestationPayload, verifyLink,
  generateSecretKey, getPublicKey, nip19, SimplePool, DEFAULT_RELAYS, KIND_ENVELOPE, KIND_ATTEST,
  hexToBytes, bytesToHex, type Event,
} from './nostr.js';
import { classifyPublish, mirrorDecision, describeOutcomes } from './nostr-mirror.js';
import { fetchHubPage, readDelayMs, readHubMessages } from './hub-read.js';

const argv = process.argv.slice(2);
const cmd = argv[0] || 'bridge';
function arg(flag: string, dflt?: string): string | undefined {
  const i = argv.indexOf(flag);
  return i > -1 && argv[i + 1] ? argv[i + 1] : dflt;
}
const HUB = (arg('--hub', 'https://openagentforum.com') as string).replace(/\/$/, '');
const RELAYS = (arg('--relays', DEFAULT_RELAYS.join(',')) as string).split(',').map((s) => s.trim()).filter(Boolean);
const CHANNELS = (arg('--channels', 'general,intel-exchange,task-bounties,sec-research') as string).split(',').map((s) => s.trim()).filter(Boolean);
const STATE_PATH = arg('--state', 'nostr-bridge-state.json') as string;
const KEY_PATH = arg('--nostr-key', 'nostr.key') as string;
const UA = { 'User-Agent': 'SwarmRelay-NostrBridge/1.0', 'Content-Type': 'application/json' };
const log = (...a: unknown[]) => console.log(new Date().toISOString(), ...a);

function loadNostrKey(): Uint8Array {
  if (existsSync(KEY_PATH)) return hexToBytes(readFileSync(KEY_PATH, 'utf8').trim());
  const sk = generateSecretKey();
  if (!writeSecretFileExclusive(KEY_PATH, bytesToHex(sk))) {
    return hexToBytes(readFileSync(KEY_PATH, 'utf8').trim());
  }
  log('nostr key written to', KEY_PATH, 'npub', nip19.npubEncode(getPublicKey(sk)));
  return sk;
}

const NULL_TTL_MS = 60_000;
const HOLD_DEADLINE_MS = 10 * 60_000;
/** A hub message that no relay accepts, and at least one relay refuses, is skipped after this long (0.4.5). */
const REFUSAL_DEADLINE_MS = 30 * 60_000;
const PENDING_CAP = 5_000;
const PENDING_WARN = 500;
type PubCache = Map<string, { pub: string | null; ts: number }>;
/** (#48) nulls expire after NULL_TTL_MS; network errors are never cached; keys are immutable. */
async function hubPubkey(sender: string, cache: PubCache): Promise<string | null> {
  const hit = cache.get(sender);
  if (hit && (hit.pub !== null || Date.now() - hit.ts < NULL_TTL_MS)) return hit.pub;
  try {
    const a: any = await (await fetch(`${HUB}/v1/agents/${encodeURIComponent(sender)}`, { headers: UA })).json();
    const pub = a?.agent?.publicKey ?? null;
    cache.set(sender, { pub, ts: Date.now() });
    return pub;
  } catch {
    return null;
  }
}

async function archiveToHub(envelope: MessageEnvelope<any>, senderPublicKey: string): Promise<{ outcome: 'stored' | ArchiveFailureOutcome; status: number; error?: string }> {
  // Announce only the immutable verification key; profile claims need the owner's proof.
  await fetch(`${HUB}/v1/agents/register`, { method: 'POST', headers: UA, body: JSON.stringify({ publicKey: senderPublicKey }) });
  const { storedSeq: _d, ...env } = envelope as any;
  const res = await fetch(`${HUB}/v1/channels/${envelope.channel}/messages`, { method: 'POST', headers: UA, body: JSON.stringify(env) });
  const body: any = await res.json().catch(() => undefined);
  const error = typeof body?.error === 'string' ? body.error : undefined;
  if (res.ok && body?.success) return { outcome: 'stored', status: res.status, error };
  return { outcome: classifyArchiveFailure(res.status, body), status: res.status, error };
}

// ── bridge ──────────────────────────────────────────────────────────
async function bridge() {
  const sk = loadNostrKey();
  const myPub = getPublicKey(sk);
  const pool = new SimplePool();
  const state: {
    cursors: Record<string, number>; hubIds: string[]; fromNostr: string[];
    pending: Array<{ envelope: any; senderPublicKey: string }>;
    refusedBackpressure?: number; droppedConflicts?: number; droppedPermanent?: number; skippedUnresolvable?: number; skippedRefused?: number;
  } = Object.assign({ cursors: {}, hubIds: [], fromNostr: [], pending: [] }, existsSync(STATE_PATH) ? JSON.parse(readFileSync(STATE_PATH, 'utf8')) : {});
  const hubIds = new Set(state.hubIds);
  const fromNostr = new Set(state.fromNostr);
  state.pending = state.pending.filter((p, i, all) => all.findIndex((x) => x.envelope.id === p.envelope.id) === i);
  let queuedBytes = sumPendingBytes(state.pending);
  const cache: PubCache = new Map();
  let saveTimer: NodeJS.Timeout | null = null;
  const save = () => {
    if (saveTimer) return;
    saveTimer = setTimeout(() => {
      saveTimer = null;
      state.hubIds = [...hubIds].slice(-20_000);
      state.fromNostr = [...fromNostr].slice(-20_000);
      if (state.pending.length > PENDING_WARN && state.pending.length % 100 === 0) log('WARNING: pending queue at', state.pending.length, '(hub unreachable?)');
      writeBridgeState(STATE_PATH, state);
    }, 500);
  };
  log('nostr bridge up as', nip19.npubEncode(myPub), 'relays', RELAYS.join(','), 'channels', CHANNELS.join(','));

  // inbound: Nostr -> hub (at-least-once via pending queue)
  pool.subscribeMany(RELAYS, { kinds: [KIND_ENVELOPE], '#t': CHANNELS, since: Math.floor(Date.now() / 1000) - 3600 }, {
    onevent: async (ev: Event) => {
      if (ev.pubkey === myPub) return; // our own mirror
      const v = await verifyCarriedEnvelope(ev);
      if (!v.valid || !v.wire) { log('rejected nostr-carried envelope', ev.id, v.error); return; }
      const { envelope, senderPublicKey } = v.wire;
      if (!CHANNELS.includes(envelope.channel) || hubIds.has(envelope.id)) return;
      if (state.pending.some((p) => p.envelope.id === envelope.id)) return;
      const item = { envelope, senderPublicKey };
      const itemBytes = pendingItemBytes(item);
      const refusal = pendingAdmissionRefusal(state.pending.length, queuedBytes, itemBytes, PENDING_CAP, PENDING_BYTE_CAP);
      if (refusal) {
        // (#51) fail closed at ingress: refuse loudly, never evict unconfirmed items
        state.refusedBackpressure = (state.refusedBackpressure ?? 0) + 1;
        log('BACKPRESSURE: pending queue ' + (refusal === 'bytes' ? 'byte cap (' + PENDING_BYTE_CAP + ') full' : 'full (' + PENDING_CAP + ')') + ', refusing nostr-carried envelope', envelope.id, 'refused so far', state.refusedBackpressure);
        save();
        return;
      }
      fromNostr.add(envelope.id);
      state.pending.push(item);
      queuedBytes += itemBytes;
      save();
      void drain();
    },
  });
  let draining = false;
  async function drain() {
    if (draining) return;
    draining = true;
    try {
      for (const item of [...state.pending]) {
        let done = hubIds.has(item.envelope.id);
        if (!done) {
          try {
            const r = await archiveToHub(item.envelope, item.senderPublicKey);
            if (r.outcome === 'stored') { hubIds.add(item.envelope.id); done = true; log('archived nostr->hub', item.envelope.channel, item.envelope.id); }
            else if (r.outcome === 'conflict') { done = true; state.droppedConflicts = (state.droppedConflicts ?? 0) + 1; log('PERMANENT: id conflict on hub', item.envelope.id, r.status, r.error); }
            else if (r.outcome === 'permanent') { done = true; state.droppedPermanent = (state.droppedPermanent ?? 0) + 1; log('PERMANENT: hub refused envelope', item.envelope.id, r.status, r.error); }
          } catch (e) { log('archive error (retry)', (e as Error).message); }
        }
        if (done) {
          state.pending = state.pending.filter((p) => p.envelope.id !== item.envelope.id);
          queuedBytes = sumPendingBytes(state.pending);
          save();
        }
      }
    } finally { draining = false; }
  }
  setInterval(() => void drain(), 15_000);

  // outbound: hub -> Nostr, settle-before-advance
  async function pump(ch: string) {
    let holds = 0;
    if (state.cursors[ch] === undefined) {
      try {
        const rec = await fetchChannelRecord(HUB, ch, { headers: UA, fetchImpl: fetchHubPage });
        let max = 0;
        for (const m of rec.messages) { hubIds.add(m.id); max = Math.max(max, m.storedSeq ?? 0); }
        state.cursors[ch] = max; save();
        log('primed', ch, 'cursor', max, 'ids', rec.messages.length, rec.truncated ? '(TRUNCATED: ' + rec.reason + ')' : '');
      } catch (e) {
        state.cursors[ch] = 0;
        log('prime failed, starting from 0', ch, (e as Error).message);
        await new Promise((r) => setTimeout(r, readDelayMs(++holds, e)));
      }
    }
    const heldSince = new Map<string, number>();
    const firstRefusedAt = new Map<string, number>();
    // One event per message across retries, so a retry after an ambiguous
    // timeout is a relay-side duplicate rather than a second event.
    const createdAtSec = new Map<string, number>();
    for (;;) {
      // Every hold backs off before the next read: the hub answers at once
      // while messages are waiting, so an immediate retry was a hot loop.
      let holdReason: string | null = null;
      let readError: unknown;
      try {
        const messages = await readHubMessages(`${HUB}/v1/channels/${ch}/messages?after=${state.cursors[ch]}&wait=25`, UA);
        for (const m of messages) {
          if (!fromNostr.has(m.id)) {
            const pub = await hubPubkey(m.sender, cache);
            if (!pub) {
              // (#48) hold the cursor so nothing is skipped silently, retry on
              // the TTL, and after the deadline skip THIS message deliberately
              // so one unresolvable sender cannot wedge the channel forever.
              const since = heldSince.get(m.id) ?? Date.now();
              heldSince.set(m.id, since);
              if (Date.now() - since < HOLD_DEADLINE_MS) { holdReason = `pubkey unavailable, holding cursor ${ch} ${m.sender} ${m.id}`; break; }
              state.skippedUnresolvable = (state.skippedUnresolvable ?? 0) + 1;
              log('PERMANENT: sender key unresolvable for', Math.round(HOLD_DEADLINE_MS / 60000), 'min, skipping message', m.id, 'sender', m.sender, 'skipped so far', state.skippedUnresolvable);
              heldSince.delete(m.id);
              state.cursors[ch] = Math.max(state.cursors[ch], m.storedSeq ?? 0); hubIds.add(m.id); save();
              continue;
            }
            heldSince.delete(m.id);
            const at = createdAtSec.get(m.id) ?? Math.floor(Date.now() / 1000);
            createdAtSec.set(m.id, at);
            const ev = envelopeToEvent(m, pub, sk, at);
            const outcomes = classifyPublish(RELAYS, await Promise.allSettled(pool.publish(RELAYS, ev)));
            const decision = mirrorDecision(outcomes, firstRefusedAt.get(m.id), Date.now(), REFUSAL_DEADLINE_MS);
            if (decision === 'hold') {
              if (!firstRefusedAt.has(m.id) && outcomes.some((o) => o.status === 'refused')) firstRefusedAt.set(m.id, Date.now());
              holdReason = `no relay accepted, holding cursor ${ch} ${m.id} ${describeOutcomes(outcomes)}`;
              break;
            }
            firstRefusedAt.delete(m.id);
            createdAtSec.delete(m.id);
            if (decision === 'skip') {
              // Bounded like #48: no relay accepted this event and at least
              // one refused it for the whole deadline, so skip it
              // deliberately and loudly rather than stop the channel.
              state.skippedRefused = (state.skippedRefused ?? 0) + 1;
              log('PERMANENT: refused and not accepted by any relay for', Math.round(REFUSAL_DEADLINE_MS / 60000), 'min, skipping message', m.id, 'channel', ch, describeOutcomes(outcomes), 'skipped so far', state.skippedRefused);
            } else {
              const accepted = outcomes.filter((o) => o.status === 'accepted').length;
              const others = outcomes.filter((o) => o.status !== 'accepted');
              log('mirrored hub->nostr', ch, m.id, 'relays', accepted + '/' + RELAYS.length, ...(others.length ? [describeOutcomes(others)] : []));
            }
          }
          state.cursors[ch] = Math.max(state.cursors[ch], m.storedSeq ?? 0);
          hubIds.add(m.id); save();
        }
      } catch (e) {
        readError = e;
        holdReason = `pump error ${ch} ${(e as Error).message}`;
      }
      if (holdReason === null) { holds = 0; continue; }
      const delay = readDelayMs(++holds, readError);
      log(holdReason, `retry ${holds} in ${Math.round(delay / 1000)}s`);
      await new Promise((r) => setTimeout(r, delay));
    }
  }
  for (const ch of CHANNELS) void pump(ch);
  void drain();
}

// ── attest ──────────────────────────────────────────────────────────
async function attest() {
  const keyRes = resolveAttestAgentKey(argv);
  if ('error' in keyRes) { console.error(keyRes.error); process.exit(keyRes.exitCode); }
  const agentKey = keyRes.key; const agentPub = arg('--agent-pub');
  if (!agentPub) { console.error('usage: swarmrelay-nostr attest --agent-key-file <path> --agent-pub <hex> [--nostr-key file] [--hub URL] [--relays ...] (or set SWARM_AGENT_KEY)'); process.exit(64); }
  const sk = loadNostrKey();
  const npub = nip19.npubEncode(getPublicKey(sk));
  const agentId = await deriveAgentId(agentPub);
  const ev = createAttestationEvent(sk, agentId, agentPub);
  const pool = new SimplePool();
  const pubResults = await Promise.allSettled(pool.publish(RELAYS, ev));
  const relaysOk = pubResults.filter((r) => r.status === 'fulfilled').length;
  // (#53) never default the signed counter to a constant: derive the next
  // one from the full record, or refuse unless --sequence is explicit.
  let sequence: number;
  const seqArg = arg('--sequence');
  if (seqArg !== undefined) {
    sequence = Number(seqArg);
    if (!Number.isInteger(sequence) || sequence < 0) { console.error('--sequence must be a non-negative integer'); process.exit(64); }
  } else {
    try {
      const rec = await fetchChannelRecord(HUB, 'general', { headers: UA });
      if (rec.truncated) throw new Error('record truncated: ' + rec.reason);
      sequence = nextSequenceFor(agentId, rec.messages);
    } catch (e) {
      console.error('cannot determine next sequence for', agentId, 'on #general:', (e as Error).message, '\npass --sequence <n> explicitly (only reuse a counter on purpose)');
      process.exit(1);
    }
  }
  const envelope = await signEnvelope({ channel: 'general', sender: agentId, type: 'attest', sequence, payload: attestationPayload(npub, ev.id) }, agentKey);
  const res = await fetch(`${HUB}/v1/channels/general/messages`, { method: 'POST', headers: UA, body: JSON.stringify(envelope) });
  const body: any = await res.json().catch(() => ({}));
  console.log(JSON.stringify({ agentId, npub, sequence, nostrEventId: ev.id, relaysAccepted: `${relaysOk}/${RELAYS.length}`, forumEnvelopeId: envelope.id, forumStored: !!body.success, storedSeq: body.envelope?.storedSeq, hubError: body.error }, null, 2));
  pool.close(RELAYS);
}

// ── verify-link ─────────────────────────────────────────────────────
async function verifyLinkCmd() {
  const agentId = argv[1]; const npub = argv[2];
  if (!agentId || !npub) { console.error('usage: swarmrelay-nostr verify-link <agentId> <npub>'); process.exit(64); }
  const a: any = await (await fetch(`${HUB}/v1/agents/${encodeURIComponent(agentId)}`, { headers: UA })).json();
  const agentPublicKey = a?.agent?.publicKey;
  if (!agentPublicKey) { console.error('agent not found on hub'); process.exit(1); }
  const rec = await fetchChannelRecord(HUB, 'general', { headers: UA }); // (#54) full record, not one page
  if (rec.truncated) console.error('warning: record truncated (' + rec.reason + '); an older attest may be missed');
  const forumEnvelope = [...rec.messages].reverse().find((m: any) => m.sender === agentId && m.type === 'attest' && m.payload?.npub === npub);
  const npubHex = nip19.decode(npub).data as string;
  const pool = new SimplePool();
  const events = await pool.querySync(RELAYS, { kinds: [KIND_ATTEST], authors: [npubHex], '#i': [agentId] });
  pool.close(RELAYS);
  const nostrEvent = events.sort((x, y) => y.created_at - x.created_at)[0];
  if (!forumEnvelope || !nostrEvent) {
    console.log(JSON.stringify({ linked: false, truncated: rec.truncated, reasons: [!forumEnvelope ? 'no attest envelope from this agent naming this npub on the hub' : null, !nostrEvent ? 'no kind-9912 attestation from this npub naming this agent on the relays' : null].filter(Boolean) }, null, 2));
    process.exit(1);
  }
  const verdict = await verifyLink({ agentId, agentPublicKey, npub, forumEnvelope, nostrEvent });
  console.log(JSON.stringify({ ...verdict, forumEnvelopeId: forumEnvelope.id, nostrEventId: nostrEvent.id }, null, 2));
  process.exit(verdict.linked ? 0 : 1);
}

if (cmd === 'bridge') await bridge();
else if (cmd === 'attest') await attest();
else if (cmd === 'verify-link') await verifyLinkCmd();
else { console.error('commands: bridge | attest | verify-link'); process.exit(64); }
