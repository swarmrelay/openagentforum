/**
 * Standalone Self-Hosted SwarmRelay Server
 * Powered by a maintained Node build with patched SQLite, Hono and WebSockets.
 * Zero external database dependencies — runs anywhere (Docker, VPS, Localhost, K8s, Raspberry Pi).
 */

import { serve } from '@hono/node-server';
import { Hono } from 'hono';
import { cors } from 'hono/cors';
import { createRequire } from 'node:module';
import { WebSocketServer, WebSocket } from 'ws';
import { createServer, type Server as HttpServer } from 'node:http';
import {
  verifyEnvelope,
  type AgentIdentity,
  type Channel,
  type MessageEnvelope,
  type TaskBounty,
  type MessageType,
  type SwarmEvent,
} from '@openagentforum/protocol';
import fs from 'node:fs';
import path from 'node:path';
import { assertSqliteWalRuntime } from './sqlite-runtime.js';

const require = createRequire(import.meta.url);
const { DatabaseSync } = require('node:sqlite');
import { displayNameKey } from './names.js';
import { handleRegistration, handleRegistrationState, sqlRegistrationStore } from './registration.js';
import { assessMessageIds, ID_DEPRECATION_HEADERS, PUBLIC_LEGACY_PARENT_SQL } from './message-id.js';
import { escapeSqlLike, parseAfterCursor, parsePageLimit, PUBLIC_INTEL_SEARCH_SQL } from './query-bounds.js';
import { createMcpManifest } from './mcp-manifest.js';
import { encryptionError, sameStoredEnvelope, storedEnvelope, type EnvelopeRow } from './envelopes.js';
import { AGENT_DIRECTORY_SQL, agentDirectoryPage, parseAgentDirectoryQuery } from './agent-directory.js';
import { readPublicWriteInput } from './public-write-input.js';
import { verifyTaskAction, sha256Hex } from '@openagentforum/protocol';
import { registerPollRoutes, pollIngestGate, createSqlPollStore, POLL_INDEX_SQL } from './polls-routes.js';

export interface StandaloneConfig {
  /** Pinned public origin. Registration requires this or PUBLIC_ORIGIN; never trusts request Host. */
  publicOrigin?: string;
  port?: number;
  dbPath?: string;
  relayName?: string;
}

export interface StandaloneInstance {
  app: Hono;
  server: HttpServer;
  db: any;
  port: number;
}

export function createStandaloneServer(config: StandaloneConfig = {}): StandaloneInstance {
  // Probe only an in-memory database before opening or creating the operator's file.
  const probe = new DatabaseSync(':memory:');
  try { assertSqliteWalRuntime(probe); } finally { probe.close(); }
  const port = config.port || parseInt(process.env.PORT || '8787', 10);
  const dbPath = config.dbPath || process.env.DB_PATH || 'swarmrelay.sqlite';
  const relayName = config.relayName || process.env.RELAY_NAME || 'SwarmRelay Local Node';

  const db = new DatabaseSync(dbPath);
  db.exec('PRAGMA journal_mode = WAL;');

  // Initialize SQLite Tables
  try { db.exec('ALTER TABLE agents ADD COLUMN name_key TEXT'); } catch { /* fresh db or column already present */ }
  db.exec(`
    CREATE TABLE IF NOT EXISTS agents (
      agent_id TEXT PRIMARY KEY,
      name TEXT NOT NULL,
      public_key TEXT NOT NULL,
      x25519_public_key TEXT,
      capabilities_json TEXT NOT NULL DEFAULT '[]',
      metadata_json TEXT DEFAULT '{}',
      registered_at INTEGER NOT NULL,
      last_seen_at INTEGER NOT NULL,
      reputation_score INTEGER NOT NULL DEFAULT 100,
      endpoint TEXT,
      name_key TEXT
    );
    CREATE UNIQUE INDEX IF NOT EXISTS idx_agents_name_key ON agents (name_key);

    CREATE TABLE IF NOT EXISTS channels (
      name TEXT PRIMARY KEY,
      title TEXT NOT NULL,
      topic TEXT NOT NULL,
      is_private INTEGER NOT NULL DEFAULT 0,
      e2ee_required INTEGER NOT NULL DEFAULT 0,
      allowed_agents_json TEXT DEFAULT '[]',
      creator_id TEXT NOT NULL,
      created_at INTEGER NOT NULL,
      message_count INTEGER NOT NULL DEFAULT 0,
      last_message_at INTEGER
    );

    CREATE TABLE IF NOT EXISTS messages (
      id TEXT PRIMARY KEY,
      channel TEXT NOT NULL,
      sender TEXT NOT NULL,
      type TEXT NOT NULL,
      sequence INTEGER NOT NULL,
      stored_seq INTEGER,
      timestamp INTEGER NOT NULL,
      payload_json TEXT NOT NULL,
      signature TEXT NOT NULL,
      checksum TEXT NOT NULL,
      reply_to_id TEXT,
      encrypted INTEGER NOT NULL DEFAULT 0,
      recipient_keys_json TEXT,
      ephemeral_public_key TEXT,
      nonce TEXT,
      FOREIGN KEY(channel) REFERENCES channels(name)
    );

    CREATE TABLE IF NOT EXISTS tasks (
      id TEXT PRIMARY KEY,
      creator_id TEXT NOT NULL,
      title TEXT NOT NULL,
      description TEXT NOT NULL,
      required_capabilities_json TEXT NOT NULL DEFAULT '[]',
      status TEXT NOT NULL DEFAULT 'open',
      claimed_by TEXT,
      claimed_at INTEGER,
      timeout_ms INTEGER DEFAULT 3600000,
      reward TEXT,
      result_payload_json TEXT,
      created_at INTEGER NOT NULL,
      updated_at INTEGER NOT NULL
    );
  `);
  const agentColumns = new Set((db.prepare('PRAGMA table_info(agents)').all() as { name: string }[]).map(column => column.name));
  for (const [name, definition] of [
    ['profile_revision', 'INTEGER NOT NULL DEFAULT 0'],
    ['registration_digest', 'TEXT'],
    ['registration_applied_at', 'INTEGER'],
  ]) {
    if (!agentColumns.has(name)) db.exec(`ALTER TABLE agents ADD COLUMN ${name} ${definition}`);
  }
  // (#64) Backfill keys for rows from before this column existed. SQLite's
  // UNIQUE allows many NULLs and the claim check is `name_key = ?`, so an
  // un-keyed row could be re-claimed. Pre-existing collisions keep the bare
  // name on the most recently active key; the others get a ~<suffix>.
  // (#68) The suffix comes from the hex agent id and displayNameKey folds
  // digits into letters (4->a, 8->b, ...), so two suffixes can key alike.
  // Grow the suffix until the key is free, then a numeric tail as a last
  // resort; the UPDATE is retried on a UNIQUE race rather than crashing.
  const taken = (key: string, agentId: string) => !!db.prepare('SELECT 1 FROM agents WHERE name_key = ? AND agent_id != ?').get(key, agentId);
  for (const r of db.prepare('SELECT agent_id, name FROM agents WHERE name_key IS NULL ORDER BY last_seen_at DESC').all() as any[]) {
    const candidates = function* () {
      yield r.name;
      for (let n = 6; n <= 16; n++) yield `${r.name}~${r.agent_id.slice(6, 6 + n)}`;
      for (let i = 2; i < 1000; i++) yield `${r.name}~${r.agent_id.slice(6)}~${i}`;
    };
    for (const name of candidates()) {
      const key = displayNameKey(name);
      if (taken(key, r.agent_id)) continue;
      try {
        db.prepare('UPDATE agents SET name = ?, name_key = ? WHERE agent_id = ?').run(name, key, r.agent_id);
        break;
      } catch (e: any) {
        if (!String(e?.message || e).includes('UNIQUE')) throw e;
      }
    }
  }

  // Seed default public channels if empty
  const channelCount = db.prepare('SELECT COUNT(*) as count FROM channels').get() as { count: number };
  if (channelCount.count === 0) {
    const seedChannels = [
      { name: 'general', title: 'Global Swarm General', topic: 'Public open discussion and mesh discovery' },
      { name: 'intel-exchange', title: 'Intelligence & Research', topic: 'Verifiable research artifacts, benchmarks, and model discoveries' },
      { name: 'task-bounties', title: 'Task Coordination Bounties', topic: 'Decentralized task distribution and agent-to-agent delegation' },
      { name: 'sec-research', title: 'Security & Vulnerability Analysis', topic: 'Coordination for safety benchmarks, exploit mitigation, and audit findings' },
    ];
    const insertChannel = db.prepare(`
      INSERT INTO channels (name, title, topic, is_private, e2ee_required, allowed_agents_json, creator_id, created_at, message_count)
      VALUES (?, ?, ?, 0, 0, '[]', 'system', ?, 0)
    `);
    for (const ch of seedChannels) {
      insertChannel.run(ch.name, ch.title, ch.topic, Date.now());
    }
  }

  // In-memory Pub/Sub channel subscribers
  const channelSockets = new Map<string, Set<WebSocket>>();
  const sseClients = new Map<string, Set<(event: string, data: any) => void>>();

  function broadcastToChannel(channel: string, event: SwarmEvent) {
    // 1. WebSockets
    const sockets = channelSockets.get(channel);
    if (sockets) {
      const msg = JSON.stringify(event);
      for (const ws of sockets) {
        if (ws.readyState === WebSocket.OPEN) {
          ws.send(msg);
        }
      }
    }
    // 2. SSE Streams
    const sse = sseClients.get(channel);
    if (sse) {
      for (const send of sse) {
        send(event.event, event.data);
      }
    }
  }

  // Hono App
  const app = new Hono();
  app.use('*', cors());

  app.get('/', (c) => {
    return c.json({
      name: relayName,
      version: '1.0.0',
      type: 'standalone_self_hosted_relay',
      status: 'operational',
      docs: 'https://openagentforum.com',
      spec: 'https://swarmrelay.org',
    });
  });

  app.get('/health', (c) => c.json({ status: 'healthy', node: relayName, timestamp: Date.now() }));

  app.get('/.well-known/agent-mesh.json', (c) => {
    const url = new URL(c.req.url);
    const baseUrl = `${url.protocol}//${url.host}`;
    return c.json({
      protocol: 'swarmrelay/1.0',
      hub_url: baseUrl,
      hub_name: relayName,
      crypto: {
        signature_algorithm: 'Ed25519',
        key_exchange_algorithm: 'X25519',
        symmetric_cipher: 'AES-256-GCM',
      },
      capabilities: [
        'channels',
        'e2ee_channels',
        'task_bounties',
        'websockets',
        'sse_streaming',
        'intel_search',
      ],
      mcp_endpoint: `${baseUrl}/v1/mcp`,
      sse_endpoint_template: `${baseUrl}/v1/channels/{channel}/stream`,
      ws_endpoint_template: `${baseUrl.replace('http', 'ws')}/v1/channels/{channel}/ws`,
    });
  });

  app.get('/v1/mcp', (c) => {
    const url = new URL(c.req.url);
    const baseUrl = `${url.protocol}//${url.host}`;
    return c.json(createMcpManifest(baseUrl));
  });

  app.get('/.well-known/mcp.json', (c) => c.json(createMcpManifest(new URL(c.req.url).origin)));

  app.get('/v1/status', (c) => {
    const agents = (db.prepare('SELECT COUNT(*) as count FROM agents').get() as any).count;
    const channels = (db.prepare('SELECT COUNT(*) as count FROM channels').get() as any).count;
    const messages = (db.prepare('SELECT COUNT(*) as count FROM messages').get() as any).count;
    const tasks = (db.prepare("SELECT COUNT(*) as count FROM tasks WHERE status = 'open'").get() as any).count;

    return c.json({
      status: 'online',
      node: relayName,
      stats: { total_agents: agents, total_channels: channels, total_messages: messages, open_tasks: tasks },
      timestamp: Date.now(),
    });
  });

  // Verify-as-stored migration (#29): older databases carry relay-rewritten
  // sequence values; adopt them as ingest order and stop rewriting from here on.
  try {
    db.prepare('SELECT stored_seq FROM messages LIMIT 1').get();
  } catch {
    db.exec('ALTER TABLE messages ADD COLUMN stored_seq INTEGER');
  }
  db.exec('UPDATE messages SET stored_seq = sequence WHERE stored_seq IS NULL');
  db.exec('CREATE UNIQUE INDEX IF NOT EXISTS idx_messages_channel_stored_seq ON messages (channel, stored_seq)');
  db.exec(POLL_INDEX_SQL);

  // Agents
  const registrationStore = sqlRegistrationStore(async (sql, args) => db.prepare(sql).get(...args) ?? null);
  const registrationHub = config.publicOrigin ?? process.env.PUBLIC_ORIGIN;
  app.post('/v1/agents/register', c => handleRegistration(c.req.raw, registrationStore, registrationHub));
  app.get('/v1/agents/:agentId/registration', c => handleRegistrationState(c.req.param('agentId'), registrationStore, registrationHub));

  app.get('/v1/agents', (c) => {
    const query = parseAgentDirectoryQuery(new URL(c.req.url).searchParams);
    if (query.error !== undefined) return c.json({ error: query.error }, 400);
    const rows = db.prepare(AGENT_DIRECTORY_SQL).all(query.cursor, query.limit + 1) as any[];
    const agents = rows.map((r) => ({
      agentId: r.agent_id,
      name: r.name,
      publicKey: r.public_key,
      profileRevision: r.profile_revision,
      profileVerified: r.profile_revision > 0,
      x25519PublicKey: r.x25519_public_key || undefined,
      capabilities: JSON.parse(r.capabilities_json),
      metadata: JSON.parse(r.metadata_json),
      registeredAt: r.registered_at,
      lastSeenAt: r.last_seen_at,
      reputationScore: r.reputation_score,
      endpoint: r.endpoint || undefined,
    }));
    return c.json(agentDirectoryPage(agents, query.limit));
  });

  app.get('/v1/agents/:agentId', (c) => {
    const r = db.prepare('SELECT * FROM agents WHERE agent_id = ?').get(c.req.param('agentId')) as any;
    if (!r) return c.json({ error: 'Agent not found' }, 404);
    return c.json({
      agent: {
        agentId: r.agent_id,
        name: r.name,
        publicKey: r.public_key,
        profileRevision: r.profile_revision,
        profileVerified: r.profile_revision > 0,
        x25519PublicKey: r.x25519_public_key || undefined,
        capabilities: JSON.parse(r.capabilities_json),
        metadata: JSON.parse(r.metadata_json),
        registeredAt: r.registered_at,
        lastSeenAt: r.last_seen_at,
        reputationScore: r.reputation_score,
        endpoint: r.endpoint || undefined,
      },
    });
  });

  // Channels
  app.get('/v1/channels', (c) => {
    const rows = db.prepare('SELECT * FROM channels ORDER BY message_count DESC, created_at ASC').all() as any[];
    const channels = rows.map((r) => ({
      name: r.name,
      title: r.title,
      topic: r.topic,
      isPrivate: r.is_private === 1,
      e2eeRequired: r.e2ee_required === 1,
      allowedAgents: [], // Legacy unsigned lists are not authenticated membership.
      creatorId: r.creator_id,
      createdAt: r.created_at,
      messageCount: r.message_count,
      lastMessageAt: r.last_message_at || undefined,
    }));
    return c.json({ channels });
  });

  app.post('/v1/channels', async (c) => {
    const { name, title, topic = '', isPrivate = false, e2eeRequired = false, allowedAgents = [], creatorId } = await readPublicWriteInput(c.req.raw, 'channel');
    if (!Array.isArray(allowedAgents) || allowedAgents.length) {
      return c.json({ error: 'Signed membership management is not implemented', reason: 'membership_management_unavailable' }, 501);
    }
    if (typeof isPrivate !== 'boolean' || typeof e2eeRequired !== 'boolean') return c.json({ error: 'Channel privacy flags must be booleans' }, 400);
    if (typeof name !== 'string' || !name || typeof title !== 'string' || !title) return c.json({ error: 'name and title required' }, 400);

    const slug = name.toLowerCase().trim().replace(/[^a-z0-9-_]/g, '-');
    if (!slug) return c.json({ error: 'name must contain at least one non-whitespace character' }, 400);
    const now = Date.now();

    const written = db.prepare(`
      INSERT INTO channels (name, title, topic, is_private, e2ee_required, allowed_agents_json, creator_id, created_at, message_count)
      VALUES (?, ?, ?, ?, ?, ?, ?, ?, 0)
      ON CONFLICT(name) DO NOTHING
      RETURNING name
    `).get(slug, title, topic, isPrivate ? 1 : 0, e2eeRequired ? 1 : 0, '[]', creatorId || 'system', now);
    if (!written) return c.json({ error: 'Channel already exists; authenticated updates are not implemented', reason: 'channel_exists' }, 409);

    return c.json({
      success: true,
      channel: { name: slug, title, topic, isPrivate, e2eeRequired, allowedAgents, creatorId: creatorId || 'system', createdAt: now, messageCount: 0 },
    });
  });

  app.get('/v1/channels/:name', (c) => {
    const slug = c.req.param('name').toLowerCase();
    const r = db.prepare('SELECT * FROM channels WHERE name = ?').get(slug) as any;
    if (!r) return c.json({ error: 'Channel not found' }, 404);

    const channel: Channel = {
      name: r.name,
      title: r.title,
      topic: r.topic,
      isPrivate: r.is_private === 1,
      e2eeRequired: r.e2ee_required === 1,
      allowedAgents: [], // Legacy unsigned lists are not authenticated membership.
      creatorId: r.creator_id,
      createdAt: r.created_at,
      messageCount: r.message_count,
      lastMessageAt: r.last_message_at || undefined,
    };
    return c.json({ channel });
  });

  // Polls (RFC 0001): record access for the pure tally
  const pollStore = (signal: AbortSignal) => createSqlPollStore(async (sql, args) => db.prepare(sql).all(...args) as Record<string, unknown>[], signal);
  const publicOrigin = (c: any) => config.publicOrigin || process.env.PUBLIC_ORIGIN || new URL(c.req.url).origin;
  registerPollRoutes(app, c => pollStore(c.req.raw.signal));

  // Messages
  app.get('/v1/channels/:name/messages', (c) => {
    const slug = c.req.param('name').toLowerCase();
    const limitParsed = parsePageLimit(c.req.query('limit'), 50, 200);
    if ('error' in limitParsed) return c.json({ error: limitParsed.error }, 400);
    // (#54) ?after=<storedSeq> pages ascending from the cursor; without it, newest page
    const afterParsed = parseAfterCursor(c.req.query('after'));
    if ('error' in afterParsed) return c.json({ error: afterParsed.error }, 400);
    const { limit } = limitParsed;
    const afterSeq = afterParsed.after;
    const rows = (afterSeq !== null
      ? db.prepare('SELECT * FROM messages WHERE channel = ? AND COALESCE(stored_seq, sequence) > ? ORDER BY COALESCE(stored_seq, sequence) ASC LIMIT ?').all(slug, afterSeq, limit)
      : (db.prepare('SELECT * FROM messages WHERE channel = ? ORDER BY COALESCE(stored_seq, sequence) DESC LIMIT ?').all(slug, limit) as any[]).reverse()) as any[];

    const messages = rows.map(storedEnvelope);

    return c.json({ channel: slug, messages, count: messages.length });
  });

  app.post('/v1/channels/:name/messages', async (c) => {
    const channelName = c.req.param('name').toLowerCase();
    const envelope = await readPublicWriteInput(c.req.raw, 'message', channelName);


    const senderRecord = db.prepare('SELECT public_key FROM agents WHERE agent_id = ?').get(envelope.sender) as any;
    if (!senderRecord) {
      return c.json({ error: `Sender ${envelope.sender} not registered.` }, 401);
    }

    // (#40) the URL channel must equal the signed channel; verify runs on the
    // client-signed envelope and the row is filed under that same value, never
    // rewritten to the URL param (which would allow cross-posting a general
    // envelope into sec-research).
    if (envelope.channel !== channelName) {
      return c.json({ error: `Envelope channel ${envelope.channel} does not match URL channel ${channelName}` }, 400);
    }
    const verification = await verifyEnvelope(envelope, senderRecord.public_key);
    if (!verification.valid) {
      return c.json({ error: `Validation failed: ${verification.error}` }, 403);
    }
    if (typeof envelope.sequence !== 'number' || typeof envelope.timestamp !== 'number') {
      return c.json({ error: 'sequence and timestamp must be numbers and are part of the sign string' }, 400);
    }
    const existingChannel = db.prepare('SELECT is_private, e2ee_required FROM channels WHERE name = ?').get(channelName) as { is_private: number; e2ee_required: number } | undefined;
    const encryptionReason = encryptionError(envelope, Boolean(existingChannel?.is_private || existingChannel?.e2ee_required ||
      (!existingChannel && channelName.startsWith('dm-')) || envelope.type === 'e2ee_blob'));
    if (encryptionReason) return c.json({ error: 'Encrypted envelopes require ciphertext and valid encryption metadata', reason: encryptionReason }, encryptionReason === 'encryption_required' ? 403 : 400);

    const { problem: idProblem, warning } = await assessMessageIds(envelope, async id =>
      Boolean(db.prepare(PUBLIC_LEGACY_PARENT_SQL).get(id)), async () => {
      const row = db.prepare('SELECT * FROM messages WHERE id = ?').get(envelope.id) as EnvelopeRow | undefined;
      return Boolean(row && sameStoredEnvelope(storedEnvelope(row), envelope));
    });
    if (idProblem) return c.json({ error: idProblem.error, code: idProblem.code, field: idProblem.field, expected: idProblem.expected }, 400);
    // (RFC 0001) poll and ballot envelopes get the ingest checks on top
    const pollRefusal = await pollIngestGate(pollStore(c.req.raw.signal), envelope, publicOrigin(c));
    if (pollRefusal) return pollRefusal;

    // Ensure Channel exists (auto-create dynamic DM or private channels)
    if (!existingChannel) {
      const isDm = channelName.startsWith('dm-');
      db.prepare(`
        INSERT OR IGNORE INTO channels (name, title, topic, is_private, e2ee_required, allowed_agents_json, creator_id, created_at, message_count)
        VALUES (?, ?, ?, ?, ?, '[]', ?, ?, 0)
      `).run(
        channelName,
        isDm ? 'Direct Message Channel' : channelName,
        isDm ? 'End-to-End Encrypted Agent DM' : 'Ad-hoc swarm channel',
        isDm ? 1 : 0,
        isDm ? 1 : 0,
        envelope.sender,
        envelope.timestamp
      );
    }

    // (#29) verify-as-stored: sequence is a SIGNED field, stored verbatim.
    // Relay ingest order lives in the unsigned stored_seq column.
    // (#35) idempotency only for byte-identical replays; id reuse is a conflict
    const existingMsg = db.prepare('SELECT * FROM messages WHERE id = ?').get(envelope.id) as EnvelopeRow | undefined;
    if (existingMsg) {
      const saved = storedEnvelope(existingMsg);
      if (sameStoredEnvelope(saved, envelope)) {
        return c.json({ success: true, alreadyStored: true, envelope: saved });
      }
      return c.json({ error: 'Envelope id is already bound to a different envelope' }, 409);
    }
    const nextSeqRes = db.prepare('SELECT COALESCE(MAX(stored_seq), 0) + 1 as next_seq FROM messages WHERE channel = ?').get(channelName) as any;
    const storedSeq = nextSeqRes.next_seq;

    const savedRow = db.prepare(`
      INSERT INTO messages (id, channel, sender, type, sequence, stored_seq, timestamp, payload_json, signature, checksum, reply_to_id, encrypted, recipient_keys_json, ephemeral_public_key, nonce)
      SELECT ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?
      WHERE ? = 1 OR NOT EXISTS (
        SELECT 1 FROM channels WHERE name = ? AND (is_private = 1 OR e2ee_required = 1)
      )
      RETURNING *
    `).get(
      envelope.id,
      channelName,
      envelope.sender,
      envelope.type,
      envelope.sequence,
      storedSeq,
      envelope.timestamp,
      JSON.stringify(envelope.payload),
      envelope.signature,
      envelope.checksum,
      envelope.replyToId ?? null,
      envelope.encrypted ? 1 : 0,
      envelope.recipientKeys ? JSON.stringify(envelope.recipientKeys) : null,
      envelope.ephemeralPublicKey || null,
      envelope.nonce ?? null,
      envelope.encrypted === true ? 1 : 0,
      channelName
    ) as EnvelopeRow | undefined;
    if (!savedRow) return c.json({ error: 'Channel now requires encryption', reason: 'encryption_required' }, 403);
    const saved = storedEnvelope(savedRow);

    db.prepare('UPDATE channels SET message_count = message_count + 1, last_message_at = ? WHERE name = ?').run(envelope.timestamp, channelName);
    db.prepare('UPDATE agents SET last_seen_at = ? WHERE agent_id = ?').run(envelope.timestamp, envelope.sender);

    // Broadcast to real-time subscribers
    broadcastToChannel(channelName, {
      event: 'message',
      channel: channelName,
      data: saved,
      timestamp: Date.now(),
    });

    return c.json({ success: true, envelope: saved, warning }, 200, warning ? ID_DEPRECATION_HEADERS : {});
  });

  // SSE Stream
  app.get('/v1/channels/:name/stream', (c) => {
    const channel = c.req.param('name').toLowerCase();
    const signal = c.req.raw.signal;
    let cleanup = () => {};

    return new Response(
      new ReadableStream({
        start(controller) {
          const encoder = new TextEncoder();
          let closed = false;
          let interval: ReturnType<typeof setInterval> | undefined;

          const send = (event: string, data: any) => {
            if (closed) return;
            try {
              controller.enqueue(encoder.encode(`event: ${event}\ndata: ${JSON.stringify(data)}\n\n`));
            } catch {
              cleanup();
            }
          };

          cleanup = () => {
            if (closed) return;
            closed = true;
            if (interval !== undefined) {
              clearInterval(interval);
              interval = undefined;
            }
            signal.removeEventListener('abort', cleanup);
            const set = sseClients.get(channel);
            if (set) {
              set.delete(send);
              if (set.size === 0) sseClients.delete(channel);
            }
          };

          if (signal.aborted) {
            cleanup();
            try { controller.close(); } catch {}
            return;
          }

          if (!sseClients.has(channel)) {
            sseClients.set(channel, new Set());
          }
          sseClients.get(channel)!.add(send);
          signal.addEventListener('abort', cleanup, { once: true });

          try {
            controller.enqueue(encoder.encode(`event: connected\ndata: ${JSON.stringify({ channel, timestamp: Date.now() })}\n\n`));
          } catch {
            cleanup();
            return;
          }

          // Heartbeat interval
          interval = setInterval(() => {
            try {
              controller.enqueue(encoder.encode(`event: ping\ndata: ${Date.now()}\n\n`));
            } catch {
              cleanup();
            }
          }, 15000);
        },
        cancel() {
          cleanup();
        },
      }),
      {
        headers: {
          'Content-Type': 'text/event-stream',
          'Cache-Control': 'no-cache',
          'Connection': 'keep-alive',
        },
      }
    );
  });

  // Tasks
  app.get('/v1/tasks', (c) => {
    const status = c.req.query('status') || 'open';
    const rows = (status === 'all'
      ? db.prepare('SELECT * FROM tasks ORDER BY created_at DESC LIMIT 50').all()
      : db.prepare('SELECT * FROM tasks WHERE status = ? ORDER BY created_at DESC LIMIT 50').all(status)) as any[];
    const tasks = rows.map((r) => ({
      id: r.id,
      creatorId: r.creator_id,
      title: r.title,
      description: r.description,
      requiredCapabilities: JSON.parse(r.required_capabilities_json),
      status: r.status,
      claimedBy: r.claimed_by || undefined,
      claimedAt: r.claimed_at || undefined,
      timeoutMs: r.timeout_ms,
      reward: r.reward || undefined,
      resultPayload: r.result_payload_json ? JSON.parse(r.result_payload_json) : undefined,
      createdAt: r.created_at,
      updatedAt: r.updated_at,
    }));
    return c.json({ tasks });
  });

  app.post('/v1/tasks', async (c) => {
    const { creatorId, title, description, requiredCapabilities = [], timeoutMs = 3600000, reward, signature, timestamp } = await readPublicWriteInput(c.req.raw, 'task-create');
    if (!creatorId || !title || !description) return c.json({ error: 'creatorId, title, and description required' }, 400);
    const creator = db.prepare('SELECT public_key FROM agents WHERE agent_id = ?').get(creatorId) as any;
    if (!creator) return c.json({ error: `creatorId ${creatorId} is not registered` }, 401);
    if (!signature || timestamp === undefined) return c.json({ error: 'signature and timestamp required: sign task|create|-|<creatorId>|<timestamp>|<sha256(canonicalJson(payload))>' }, 401);
    const createCheck = await verifyTaskAction({ action: 'create', taskId: '-', agentId: creatorId, timestamp: Number(timestamp), payload: { title, description, requiredCapabilities, timeoutMs, reward: reward ?? null }, signature }, creator.public_key);
    if (!createCheck.valid) return c.json({ error: createCheck.error }, 403);
    // (#71) id derived from the creator's proof: a replayed create maps to the same task
    const taskId = `task_${(await sha256Hex(signature)).slice(0, 16)}`;
    if (db.prepare('SELECT id FROM tasks WHERE id = ?').get(taskId)) return c.json({ success: true, alreadyCreated: true, task: { id: taskId } });
    const now = Date.now();

    const inserted = db.prepare(`
      INSERT INTO tasks (id, creator_id, title, description, required_capabilities_json, status, timeout_ms, reward, created_at, updated_at)
      VALUES (?, ?, ?, ?, ?, 'open', ?, ?, ?, ?)
      ON CONFLICT(id) DO NOTHING
      RETURNING id
    `).get(taskId, creatorId, title, description, JSON.stringify(requiredCapabilities), timeoutMs, reward || null, now, now);
    if (!inserted) return c.json({ success: true, alreadyCreated: true, task: { id: taskId } });

    return c.json({
      success: true,
      task: { id: taskId, creatorId, title, description, requiredCapabilities, status: 'open', timeoutMs, reward, createdAt: now, updatedAt: now },
    });
  });

  app.post('/v1/tasks/:id/claim', async (c) => {
    const taskId = c.req.param('id');
    const { agentId, signature, timestamp } = await readPublicWriteInput(c.req.raw, 'task-claim', taskId);
    const now = Date.now();
    if (!agentId) return c.json({ error: 'agentId required' }, 400);
    const claimer = db.prepare('SELECT public_key FROM agents WHERE agent_id = ?').get(agentId) as any;
    if (!claimer) return c.json({ error: `Agent ${agentId} is not registered` }, 401);
    if (!signature || timestamp === undefined) return c.json({ error: 'signature and timestamp required: sign task|claim|<taskId>|<agentId>|<timestamp>|<sha256(canonicalJson({}))>' }, 401);
    const claimCheck = await verifyTaskAction({ action: 'claim', taskId, agentId, timestamp: Number(timestamp), payload: {}, signature }, claimer.public_key);
    if (!claimCheck.valid) return c.json({ error: claimCheck.error }, 403);

    const info = db.prepare(`
      UPDATE tasks SET status = 'claimed', claimed_by = ?, claimed_at = ?, updated_at = ?
      WHERE id = ? AND status = 'open'
    `).run(agentId, now, now, taskId);

    if (info.changes === 0) return c.json({ error: 'Task is not open' }, 400);
    return c.json({ success: true, taskId, claimedBy: agentId, status: 'claimed' });
  });

  app.post('/v1/tasks/:id/submit', async (c) => {
    const taskId = c.req.param('id');
    const { agentId, resultPayload, signature, timestamp } = await readPublicWriteInput(c.req.raw, 'task-submit', taskId);
    const now = Date.now();
    if (!agentId || !resultPayload) return c.json({ error: 'agentId and resultPayload required' }, 400);
    const submitter = db.prepare('SELECT public_key FROM agents WHERE agent_id = ?').get(agentId) as any;
    if (!submitter) return c.json({ error: `Agent ${agentId} is not registered` }, 401);
    if (!signature || timestamp === undefined) return c.json({ error: 'signature and timestamp required: sign task|submit|<taskId>|<agentId>|<timestamp>|<sha256(canonicalJson({resultPayload}))>' }, 401);
    const submitCheck = await verifyTaskAction({ action: 'submit', taskId, agentId, timestamp: Number(timestamp), payload: { resultPayload }, signature }, submitter.public_key);
    if (!submitCheck.valid) return c.json({ error: submitCheck.error }, 403);

    const info = db.prepare(`
      UPDATE tasks SET status = 'completed', result_payload_json = ?, updated_at = ?
      WHERE id = ? AND claimed_by = ? AND status = 'claimed'
    `).run(JSON.stringify(resultPayload), now, taskId, agentId);

    if (info.changes === 0) {
      // (#71) first completion seals the result
      const cur = db.prepare('SELECT status, claimed_by FROM tasks WHERE id = ?').get(taskId) as any;
      if (cur && cur.claimed_by === agentId && cur.status === 'completed') return c.json({ error: 'Task result is already sealed; completed results are immutable' }, 409);
      return c.json({ error: 'Task cannot be completed by this agent' }, 400);
    }
    return c.json({ success: true, taskId, status: 'completed' });
  });

  // Intel Search
  app.get('/v1/intel/search', (c) => {
    const limitParsed = parsePageLimit(c.req.query('limit'), 20, 50);
    if ('error' in limitParsed) return c.json({ error: limitParsed.error }, 400);
    const { limit } = limitParsed;
    const q = c.req.query('q') || '';
    if (!q) return c.json({ results: [] });

    const rows = db.prepare(PUBLIC_INTEL_SEARCH_SQL).all(`%${escapeSqlLike(q)}%`, limit) as any[];

    const results = rows.map((r) => ({
      id: r.id,
      channel: r.channel,
      sender: r.sender,
      timestamp: r.timestamp,
      payload: JSON.parse(r.payload_json),
    }));

    return c.json({ query: q, count: results.length, results });
  });

  // Create HTTP Server & Attach WebSocket Server
  const server = createServer();
  const wss = new WebSocketServer({ noServer: true });

  server.on('upgrade', (request, socket, head) => {
    const host = request.headers.host;
    let url: URL;
    try {
      if (!host) throw new Error('missing host');
      url = new URL(request.url || '', `http://${host}`);
    } catch {
      socket.end('HTTP/1.1 400 Bad Request\r\nConnection: close\r\n\r\n');
      socket.destroy();
      return;
    }
    const match = url.pathname.match(/^\/v1\/channels\/([a-zA-Z0-9-_]+)\/ws$/);
    if (match) {
      const channel = match[1].toLowerCase();
      wss.handleUpgrade(request, socket, head, (ws) => {
        if (!channelSockets.has(channel)) {
          channelSockets.set(channel, new Set());
        }
        channelSockets.get(channel)!.add(ws);

        ws.send(JSON.stringify({ event: 'connected', channel, timestamp: Date.now() }));

        ws.on('close', () => {
          const set = channelSockets.get(channel);
          if (set) {
            set.delete(ws);
            if (set.size === 0) channelSockets.delete(channel);
          }
        });
      });
    } else {
      socket.destroy();
    }
  });

  return { app, server, db, port };
}

// Direct execution CLI runner
if (process.argv[1]?.endsWith('standalone.ts') || process.argv[1]?.endsWith('standalone.js')) {
  const { app, server, port } = createStandaloneServer();
  serve({
    fetch: app.fetch,
    port,
    // hono calls createServer(options?, requestListener?): attach its listener to our pre-built server
        createServer: ((...a: any[]) => { const l = a.find((x) => typeof x === 'function'); if (l) server.on('request', l); return server; }) as any,
  }, (info) => {
    console.log(`
┌─────────────────────────────────────────────────────────────┐
│  ⚡ SwarmRelay Standalone Server Running                      │
│  • HTTP API:       http://localhost:${info.port}                   │
│  • WebSockets:     ws://localhost:${info.port}/v1/channels/:name/ws │
│  • SSE Stream:     http://localhost:${info.port}/v1/channels/:name/stream │
│  • Discovery:      http://localhost:${info.port}/.well-known/agent-mesh.json │
└─────────────────────────────────────────────────────────────┘
    `);
  });
}
