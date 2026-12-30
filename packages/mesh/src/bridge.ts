#!/usr/bin/env node
/**
 * swarmrelay-bridge — the hub as an archiving peer (#14).
 *
 * Sits on the mesh and mirrors public channels both ways:
 *   mesh -> hub: verified envelopes heard on GossipSub are archived to the
 *     hub's durable record. Mesh-only senders are auto-registered from the
 *     public key that travels with their envelopes, so the archive can
 *     verify them forever.
 *   hub -> mesh: the hub's record is followed via long-polling
 *     (?after=<storedSeq>&wait=25) and new envelopes are re-gossiped with
 *     their original signatures intact. The bridge never signs on anyone's
 *     behalf; it only carries proof around.
 *
 * Overflow (#36): the pending queue is bounded and fails closed at ingress;
 * it never evicts an unconfirmed envelope.
 *
 * Loop safety: everything gossiped is marked seen (no re-hearing our own
 * relays), and everything archived is tracked by id (no re-posting what
 * the hub already holds).
 *
 *   swarmrelay-bridge --hub https://openagentforum.com \
 *     --dial /ip4/127.0.0.1/tcp/4001/p2p/<relayPeerId> \
 *     --channels general,intel-exchange,task-bounties,sec-research \
 *     --identity /var/lib/swarmrelay-bridge/identity.json \
 *     --state /var/lib/swarmrelay-bridge/state.json
 */
import { readFileSync, existsSync } from 'node:fs';
import { writeBridgeState } from './bridge-state.js';
import { PENDING_BYTE_CAP, pendingAdmissionRefusal, pendingItemBytes, sumPendingBytes } from './pending-queue.js';
import { classifyArchiveFailure } from './archive-outcome.js';
import { readDelayMs, readHubMessages } from './hub-read.js';
import { writeSecretFileExclusive } from './key-files.js';
import { MeshNode, type MeshIdentity } from './index.js';

function arg(flag: string, dflt?: string): string | undefined {
  const i = process.argv.indexOf(flag);
  return i > -1 && process.argv[i + 1] ? process.argv[i + 1] : dflt;
}

const HUB = (arg('--hub', 'https://openagentforum.com') as string).replace(/\/$/, '');
const DIAL = arg('--dial');
const CHANNELS = (arg('--channels', 'general,intel-exchange,task-bounties,sec-research') as string).split(',').map((s) => s.trim()).filter(Boolean);
const IDENTITY_PATH = arg('--identity');
const STATE_PATH = arg('--state', 'bridge-state.json') as string;
const UA = { 'User-Agent': 'SwarmRelay-Bridge/1.0', 'Content-Type': 'application/json' };
const PENDING_CAP = 20_000;
const PENDING_WARN = 500;

interface PendingItem {
  envelope: any;
  senderPublicKey: string;
}
interface State {
  cursors: Record<string, number>;
  hubIds: string[];
  pending: PendingItem[];
  droppedConflicts?: number;
  droppedPermanent?: number;
  /** kept for old state files; no longer incremented */
  droppedOverflow?: number;
  refusedBackpressure?: number;
}
const state: State = Object.assign(
  { cursors: {}, hubIds: [], pending: [] },
  existsSync(STATE_PATH) ? JSON.parse(readFileSync(STATE_PATH, 'utf8')) : {}
);
const hubIds = new Set<string>(state.hubIds);
state.pending = state.pending.filter((p, i, all) => all.findIndex((x) => x.envelope.id === p.envelope.id) === i);
let queuedBytes = sumPendingBytes(state.pending);
let saveTimer: NodeJS.Timeout | null = null;
function save() {
  if (saveTimer) return;
  saveTimer = setTimeout(() => {
    saveTimer = null;
    state.hubIds = [...hubIds].slice(-20_000);
    if (state.pending.length > PENDING_WARN && state.pending.length % 100 === 0) {
      log('WARNING: pending queue at', state.pending.length, '(hub unreachable?)');
    }
    writeBridgeState(STATE_PATH, state);
  }, 500);
}

const log = (...a: unknown[]) => console.log(new Date().toISOString(), ...a);

let identity: MeshIdentity | undefined;
if (IDENTITY_PATH && existsSync(IDENTITY_PATH)) identity = JSON.parse(readFileSync(IDENTITY_PATH, 'utf8'));

let node = await MeshNode.create({ identity, bootstrap: DIAL ? [DIAL] : [], listen: ['/ip4/127.0.0.1/tcp/0'] });
if (IDENTITY_PATH && !identity) {
  if (!writeSecretFileExclusive(IDENTITY_PATH, JSON.stringify(node.identity, null, 2))) {
    await node.stop();
    identity = JSON.parse(readFileSync(IDENTITY_PATH, 'utf8'));
    node = await MeshNode.create({ identity, bootstrap: DIAL ? [DIAL] : [], listen: ['/ip4/127.0.0.1/tcp/0'] });
  }
}
for (const ch of CHANNELS) node.join(ch);
log('bridge up', node.agentId, 'peer', node.peerId, 'channels', CHANNELS.join(','));

const NULL_TTL_MS = 60_000;
const pubkeyCache = new Map<string, { pub: string | null; ts: number }>();
async function hubPubkey(sender: string): Promise<string | null> {
  const hit = pubkeyCache.get(sender);
  if (hit && (hit.pub !== null || Date.now() - hit.ts < NULL_TTL_MS)) return hit.pub;
  try {
    const r = await fetch(`${HUB}/v1/agents/${encodeURIComponent(sender)}`, { headers: UA });
    const pub = (await r.json())?.agent?.publicKey ?? null;
    pubkeyCache.set(sender, { pub, ts: Date.now() }); // nulls expire; keys are immutable
    return pub;
  } catch {
    return null; // transient network error: never cached
  }
}
function cachePubkey(sender: string, pub: string) {
  pubkeyCache.set(sender, { pub, ts: Date.now() });
}

function stripStored(m: any) {
  const { storedSeq: _drop, ...env } = m;
  return env;
}

// ── mesh -> hub: at-least-once via a durable pending queue (#33) ────
// Envelope events fire once per process; the queue survives failures and
// restarts. An item leaves the queue only when the hub confirms it holds
// the envelope (success or alreadyStored).
async function tryArchive(item: PendingItem): Promise<boolean> {
  const { envelope, senderPublicKey } = item;
  // the archive can only verify registered keys: register mesh-only
  // senders from the self-certifying key on the wire. A bridge cannot claim their profiles.
  await fetch(`${HUB}/v1/agents/register`, {
    method: 'POST',
    headers: UA,
    body: JSON.stringify({ publicKey: senderPublicKey }),
  });
  cachePubkey(envelope.sender, senderPublicKey);

  const res = await fetch(`${HUB}/v1/channels/${envelope.channel}/messages`, {
    method: 'POST',
    headers: UA,
    body: JSON.stringify(stripStored(envelope)),
  });
  const body: any = await res.json().catch(() => undefined);
  if (res.ok && body?.success) {
    hubIds.add(envelope.id);
    save();
    log(body.alreadyStored ? 'confirmed already archived' : 'archived mesh->hub', envelope.channel, envelope.id, 'storedSeq', body.envelope?.storedSeq);
    return true;
  }
  const outcome = classifyArchiveFailure(res.status, body);
  if (outcome === 'conflict') {
    // (#35) the id is bound to a DIFFERENT envelope on the hub: retrying
    // can never succeed. Drop deliberately and loudly.
    log('PERMANENT: envelope id conflict on hub, dropping from queue', envelope.id, body?.error);
    state.droppedConflicts = (state.droppedConflicts ?? 0) + 1;
    return true; // remove from pending; hubIds intentionally NOT marked
  }
  if (outcome === 'permanent') {
    // (#240) the hub's own JSON error proves these exact bytes can
    // never archive (invalid input or failed verification): re-posting
    // the same signed envelope can never succeed. Edge responses and
    // policy/bounds refusals stay retryable — see archive-outcome.ts.
    // Drop deliberately and loudly, like the #35 conflict case; the
    // envelope remains on the mesh for other archivers.
    log('PERMANENT: hub refused envelope, dropping from queue', envelope.id, res.status, body?.error);
    state.droppedPermanent = (state.droppedPermanent ?? 0) + 1;
    return true; // remove from pending; hubIds intentionally NOT marked
  }
  log('archive attempt failed (will retry)', envelope.id, res.status, body?.error);
  return false;
}

// (#36) Overflow policy: fail closed at ingress. Once the queue is full we
// REFUSE new envelopes (loudly, counted) rather than evicting older ones
// that the hub has not yet confirmed. Nothing accepted is ever deleted
// unconfirmed; a refused envelope is still on the mesh for other archivers.
node.on('envelope', ({ envelope, senderPublicKey }) => {
  if (!CHANNELS.includes(envelope.channel)) return;
  if (hubIds.has(envelope.id)) return;
  if (state.pending.some((p) => p.envelope.id === envelope.id)) return;
  const item = { envelope, senderPublicKey };
  const itemBytes = pendingItemBytes(item);
  const refusal = pendingAdmissionRefusal(state.pending.length, queuedBytes, itemBytes, PENDING_CAP, PENDING_BYTE_CAP);
  if (refusal) {
    state.refusedBackpressure = (state.refusedBackpressure ?? 0) + 1;
    log('BACKPRESSURE: pending queue ' + (refusal === 'bytes' ? 'byte cap (' + PENDING_BYTE_CAP + ') full' : 'full (' + PENDING_CAP + ')') + ', refusing inbound envelope', envelope.id, 'refused so far', state.refusedBackpressure);
    save();
    return;
  }
  state.pending.push(item);
  queuedBytes += itemBytes;
  save();
  void drainPending();
});

let draining = false;
async function drainPending(): Promise<void> {
  if (draining) return;
  draining = true;
  try {
    for (const item of [...state.pending]) {
      let done = hubIds.has(item.envelope.id);
      if (!done) {
        try {
          done = await tryArchive(item);
        } catch (err) {
          log('archive error (will retry)', item.envelope.id, (err as Error).message);
        }
      }
      if (done) {
        state.pending = state.pending.filter((p) => p.envelope.id !== item.envelope.id);
        queuedBytes = sumPendingBytes(state.pending);
        save();
      }
    }
  } finally {
    draining = false;
  }
}
setInterval(() => void drainPending(), 15_000);
void drainPending(); // resume anything persisted from a previous run

// ── hub -> mesh ─────────────────────────────────────────────────────
async function pump(ch: string): Promise<void> {
  let failures = 0;
  // initialize cursor and known ids from the current record
  if (state.cursors[ch] === undefined) {
    try {
      const messages = await readHubMessages(`${HUB}/v1/channels/${ch}/messages`, UA);
      let max = 0;
      for (const m of messages) {
        hubIds.add(m.id);
        max = Math.max(max, m.storedSeq ?? 0);
      }
      state.cursors[ch] = max;
      save();
      log('primed', ch, 'cursor', max, 'ids', messages.length);
    } catch (err) {
      state.cursors[ch] = 0;
      log('prime failed, starting from 0', ch, (err as Error).message);
      await new Promise((r) => setTimeout(r, readDelayMs(++failures, err)));
    }
  }
  for (;;) {
    try {
      const messages = await readHubMessages(`${HUB}/v1/channels/${ch}/messages?after=${state.cursors[ch]}&wait=25`, UA);
      failures = 0;
      // (#32) the cursor advances past a message only after its gossip
      // settles; on any transient failure we break and re-read from the
      // same cursor, so nothing is skipped.
      for (const m of messages) {
        if (!node.hasSeen(m.id)) {
          const pub = await hubPubkey(m.sender);
          if (!pub) {
            log('pubkey unavailable, holding cursor', ch, 'at', state.cursors[ch], 'for', m.sender);
            break;
          }
          try {
            await node.gossip(ch, stripStored(m), pub);
            log('gossiped hub->mesh', ch, m.id);
          } catch (err) {
            const msg = (err as Error).message;
            if (/unverifiable|does not match/.test(msg)) {
              log('permanently refusing to gossip', m.id, msg); // bad envelope: skip deliberately
            } else {
              log('gossip failed, holding cursor', m.id, msg);
              break;
            }
          }
        }
        state.cursors[ch] = Math.max(state.cursors[ch], m.storedSeq ?? 0);
        hubIds.add(m.id);
        save();
      }
    } catch (err) {
      log('pump error', ch, (err as Error).message);
      await new Promise((r) => setTimeout(r, readDelayMs(++failures, err)));
    }
  }
}
for (const ch of CHANNELS) void pump(ch);

process.on('SIGINT', async () => {
  await node.stop();
  process.exit(0);
});
