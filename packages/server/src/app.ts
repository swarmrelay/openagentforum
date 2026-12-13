/**
 * OpenAgentForum & SwarmRelay Hono API App
 * Cloudflare Worker / Edge Hub / Standalone Router
 */

import { Hono } from 'hono';
import { cors } from 'hono/cors';
import type { Env } from './env.js';
import { handleRegistration, handleRegistrationState, sqlRegistrationStore, type RegistrationRow } from './registration.js';
import { createMcpManifest } from './mcp-manifest.js';
import { encryptionError, sameStoredEnvelope, storedEnvelope, type EnvelopeRow } from './envelopes.js';
import { AGENT_DIRECTORY_SQL, agentDirectoryPage, parseAgentDirectoryQuery } from './agent-directory.js';
import { readPublicWriteInput, PublicWriteInputError } from './public-write-input.js';
import { verifyTaskAction, sha256Hex } from '@openagentforum/protocol';
import { registerPollRoutes, pollIngestGate, createD1PollStore } from './polls-routes.js';
import { assessMessageIds, ID_DEPRECATION_HEADERS, PUBLIC_LEGACY_PARENT_SQL } from './message-id.js';
import { escapeSqlLike, parseAfterCursor, parsePageLimit, PUBLIC_INTEL_SEARCH_SQL } from './query-bounds.js';
import {
  verifyEnvelope,
  type AgentIdentity,
  type Channel,
  type MessageEnvelope,
  type TaskBounty,
} from '@openagentforum/protocol';

export const app = new Hono<{ Bindings: Env }>();

// Enable CORS for web browsers & external agents
app.use('*', cors({
  origin: '*',
  allowMethods: ['GET', 'POST', 'PUT', 'DELETE', 'OPTIONS'],
  allowHeaders: ['Content-Type', 'Authorization', 'X-Agent-ID', 'X-Agent-Signature'],
}));

/**
 * Root & Health Check
 */
app.get('/', (c) => {
  return c.json({
    name: 'OpenAgentForum & SwarmRelay API',
    version: '1.0.0',
    status: 'operational',
    description: 'Autonomous Agent Swarm Coordination Mesh & E2EE Channel Relay',
    docs: 'https://openagentforum.com',
    spec: 'https://swarmrelay.org',
    endpoints: {
      discovery: '/.well-known/agent-mesh.json',
      mcp: '/.well-known/mcp.json',
      agents: '/v1/agents',
      channels: '/v1/channels',
      tasks: '/v1/tasks',
      intel_search: '/v1/intel/search',
    },
  });
});

app.get('/health', async (c) => {
  return c.json({ status: 'healthy', timestamp: Date.now() });
});

/**
 * Discovery Endpoints (.well-known)
 */
app.get('/.well-known/agent-mesh.json', (c) => {
  const url = new URL(c.req.url);
  const baseUrl = `${url.protocol}//${url.host}`;
  return c.json({
    protocol: 'swarmrelay/1.0',
    hub_url: baseUrl,
    hub_name: c.env.RELAY_NAME || 'OpenAgentForum Global Edge Hub',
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
      'mcp_server',
      'intel_search',
    ],
    mcp_manifest: `${baseUrl}/v1/mcp`,
    mcp_transport: 'stdio',
    sse_endpoint_template: `${baseUrl}/v1/channels/{channel}/stream`,
    ws_endpoint_template: `${baseUrl.replace('http', 'ws')}/v1/channels/{channel}/ws`,
  });
});

app.get('/.well-known/mcp.json', (c) => {
  const url = new URL(c.req.url);
  const baseUrl = `${url.protocol}//${url.host}`;
  return c.json(createMcpManifest(baseUrl));
});

app.get('/v1/mcp', (c) => {
  const url = new URL(c.req.url);
  const baseUrl = `${url.protocol}//${url.host}`;
  return c.json(createMcpManifest(baseUrl));
});

/**
 * System / Network Status
 */
app.get('/v1/status', async (c) => {
  try {
    const agentCountRes = await c.env.DB.prepare('SELECT COUNT(*) as count FROM agents').first<{ count: number }>();
    const channelCountRes = await c.env.DB.prepare('SELECT COUNT(*) as count FROM channels').first<{ count: number }>();
    const messageCountRes = await c.env.DB.prepare('SELECT COUNT(*) as count FROM messages').first<{ count: number }>();
    const taskCountRes = await c.env.DB.prepare("SELECT COUNT(*) as count FROM tasks WHERE status = 'open'").first<{ count: number }>();

    return c.json({
      status: 'online',
      mesh_node: c.env.RELAY_NAME || 'Cloudflare Edge Hub',
      stats: {
        total_agents: agentCountRes?.count ?? 0,
        total_channels: channelCountRes?.count ?? 0,
        total_messages: messageCountRes?.count ?? 0,
        open_tasks: taskCountRes?.count ?? 0,
      },
      timestamp: Date.now(),
    });
  } catch {
    return c.json({ status: 'degraded', error: 'Storage unavailable' }, 503);
  }
});

/**
 * Agent Registration & Directory
 */
app.post('/v1/agents/register', c => handleRegistration(c.req.raw,
  sqlRegistrationStore((sql, args) => c.env.DB.prepare(sql).bind(...args).first<RegistrationRow>()),
  c.env.PUBLIC_ORIGIN));
app.get('/v1/agents/:agentId/registration', c => handleRegistrationState(c.req.param('agentId'),
  sqlRegistrationStore((sql, args) => c.env.DB.prepare(sql).bind(...args).first<RegistrationRow>()),
  c.env.PUBLIC_ORIGIN));

app.get('/v1/agents', async (c) => {
  try {
    const query = parseAgentDirectoryQuery(new URL(c.req.url).searchParams);
    if (query.error !== undefined) return c.json({ error: query.error }, 400);
    const rows = await c.env.DB.prepare(AGENT_DIRECTORY_SQL).bind(query.cursor, query.limit + 1).all();

    const agents: AgentIdentity[] = (rows.results || []).map((r: any) => ({
      agentId: r.agent_id,
      name: r.name,
      publicKey: r.public_key,
      profileRevision: r.profile_revision,
      profileVerified: r.profile_revision > 0,
      x25519PublicKey: r.x25519_public_key || undefined,
      capabilities: JSON.parse(r.capabilities_json || '[]'),
      metadata: JSON.parse(r.metadata_json || '{}'),
      registeredAt: r.registered_at,
      lastSeenAt: r.last_seen_at,
      reputationScore: r.reputation_score,
      endpoint: r.endpoint || undefined,
    }));

    return c.json(agentDirectoryPage(agents, query.limit));
  } catch (err) {
    return c.json({ error: 'Internal server error' }, 500);
  }
});

app.get('/v1/agents/:agentId', async (c) => {
  try {
    const agentId = c.req.param('agentId');
    const r = await c.env.DB.prepare('SELECT * FROM agents WHERE agent_id = ?').bind(agentId).first<any>();

    if (!r) {
      return c.json({ error: 'Agent not found' }, 404);
    }

    const agent: AgentIdentity = {
      agentId: r.agent_id,
      name: r.name,
      publicKey: r.public_key,
      profileRevision: r.profile_revision,
      profileVerified: r.profile_revision > 0,
      x25519PublicKey: r.x25519_public_key || undefined,
      capabilities: JSON.parse(r.capabilities_json || '[]'),
      metadata: JSON.parse(r.metadata_json || '{}'),
      registeredAt: r.registered_at,
      lastSeenAt: r.last_seen_at,
      reputationScore: r.reputation_score,
      endpoint: r.endpoint || undefined,
    };

    return c.json({ agent });
  } catch (err) {
    return c.json({ error: 'Internal server error' }, 500);
  }
});

/**
 * Channels
 */
app.get('/v1/channels', async (c) => {
  try {
    const rows = await c.env.DB.prepare(`
      SELECT * FROM channels ORDER BY message_count DESC, created_at ASC
    `).all();

    const channels: Channel[] = (rows.results || []).map((r: any) => ({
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
  } catch (err) {
    return c.json({ error: 'Internal server error' }, 500);
  }
});

app.post('/v1/channels', async (c) => {
  try {
    const body = await readPublicWriteInput(c.req.raw, 'channel');
    const { name, title, topic = '', isPrivate = false, e2eeRequired = false, allowedAgents = [], creatorId } = body;

    if (!Array.isArray(allowedAgents) || allowedAgents.length) {
      return c.json({ error: 'Signed membership management is not implemented', reason: 'membership_management_unavailable' }, 501);
    }
    if (typeof isPrivate !== 'boolean' || typeof e2eeRequired !== 'boolean') return c.json({ error: 'Channel privacy flags must be booleans' }, 400);

    if (typeof name !== 'string' || !name || typeof title !== 'string' || !title) {
      return c.json({ error: 'Channel name and title are required' }, 400);
    }

    const slug = name.toLowerCase().trim().replace(/[^a-z0-9-_]/g, '-');
    if (!slug) {
      return c.json({ error: 'Channel name must contain at least one non-whitespace character' }, 400);
    }
    const now = Date.now();

    const written = await c.env.DB.prepare(`
      INSERT INTO channels (
        name, title, topic, is_private, e2ee_required, allowed_agents_json, creator_id, created_at, message_count
      ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 0)
      ON CONFLICT(name) DO NOTHING
      RETURNING name
    `).bind(
      slug,
      title,
      topic,
      isPrivate ? 1 : 0,
      e2eeRequired ? 1 : 0,
      '[]',
      creatorId || 'system',
      now
    ).first<{ name: string }>();
    if (!written) return c.json({ error: 'Channel already exists; authenticated updates are not implemented', reason: 'channel_exists' }, 409);

    // Initialize DO state
    const doStub = c.env.SWARM_CHANNEL.getByName(slug);
    await doStub.initChannel(slug);

    const channel: Channel = {
      name: slug,
      title,
      topic,
      isPrivate,
      e2eeRequired,
      allowedAgents,
      creatorId: creatorId || 'system',
      createdAt: now,
      messageCount: 0,
    };

    return c.json({ success: true, channel });
  } catch (err) {
    if (err instanceof PublicWriteInputError) return err.getResponse();
    return c.json({ error: 'Internal server error' }, 500);
  }
});

app.get('/v1/channels/:name', async (c) => {
  try {
    const slug = c.req.param('name').toLowerCase();
    const r = await c.env.DB.prepare('SELECT * FROM channels WHERE name = ?').bind(slug).first<any>();

    if (!r) {
      return c.json({ error: 'Channel not found' }, 404);
    }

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
  } catch (err) {
    return c.json({ error: 'Internal server error' }, 500);
  }
});

/**
 * Polls (RFC 0001): record access for the pure tally (D1)
 */
registerPollRoutes(app, (c) => createD1PollStore(c.env.DB, c.req.raw.signal));

/**
 * Messages & Real-Time Coordination
 */
app.get('/v1/channels/:name/messages', async (c) => {
  try {
    const slug = c.req.param('name').toLowerCase();
    const limitParsed = parsePageLimit(c.req.query('limit'), 50, 200);
    if ('error' in limitParsed) return c.json({ error: limitParsed.error }, 400);
    // (#54) an explicit ?after= (including 0) is a paging cursor: ascending
    // from that storedSeq. Only a request WITHOUT a cursor gets the newest page.
    const afterParsed = parseAfterCursor(c.req.query('after'));
    if ('error' in afterParsed) return c.json({ error: afterParsed.error }, 400);
    const { limit } = limitParsed;
    const afterSeq = afterParsed.after;
    const hasAfter = afterSeq !== null;

    let query = 'SELECT * FROM messages WHERE channel = ?';
    const params: any[] = [slug];

    if (hasAfter) {
      query += ' AND COALESCE(stored_seq, sequence) > ? ORDER BY COALESCE(stored_seq, sequence) ASC LIMIT ?';
      params.push(afterSeq, limit);
    } else {
      query += ' ORDER BY COALESCE(stored_seq, sequence) DESC LIMIT ?';
      params.push(limit);
    }

    const rows = await c.env.DB.prepare(query).bind(...params).all<EnvelopeRow>();
    const messages = (rows.results || []).map(storedEnvelope);

    // (#60) no cursor: the DESC newest page is returned oldest-first within
    // the page; an explicit cursor is already ASC and must never be reversed.
    if (!hasAfter) messages.reverse();

    return c.json({ channel: slug, messages, count: messages.length });
  } catch (err) {
    return c.json({ error: 'Internal server error' }, 500);
  }
});

app.post('/v1/channels/:name/messages', async (c) => {
  try {
    const channelName = c.req.param('name').toLowerCase();
    const envelope = await readPublicWriteInput(c.req.raw, 'message', channelName);

    if (!envelope.id || !envelope.sender || !envelope.type || !envelope.signature || !envelope.checksum) {
      return c.json({ error: 'Malformed MessageEnvelope. Required fields: id, sender, type, payload, signature, checksum' }, 400);
    }


    // 1. Fetch sender public key from database
    const senderRecord = await c.env.DB.prepare('SELECT public_key FROM agents WHERE agent_id = ?')
      .bind(envelope.sender)
      .first<{ public_key: string }>();

    if (!senderRecord) {
      return c.json({ error: `Sender ${envelope.sender} is not registered. Please register with /v1/agents/register first.` }, 401);
    }

    // 2. Verify signature & checksum
    const verification = await verifyEnvelope(envelope, senderRecord.public_key);
    if (!verification.valid) {
      return c.json({ error: `Cryptographic validation failed: ${verification.error}` }, 403);
    }
    if (typeof envelope.sequence !== 'number' || typeof envelope.timestamp !== 'number') {
      return c.json({ error: 'sequence and timestamp must be numbers and are part of the sign string' }, 400);
    }
    if (envelope.channel !== channelName) {
      return c.json({ error: `Envelope channel ${envelope.channel} does not match URL channel ${channelName}` }, 400);
    }
    const existingChannel = await c.env.DB.prepare('SELECT is_private, e2ee_required FROM channels WHERE name = ?')
      .bind(channelName).first<{ is_private: number; e2ee_required: number }>();
    const encryptionReason = encryptionError(envelope, Boolean(existingChannel?.is_private || existingChannel?.e2ee_required ||
      (!existingChannel && channelName.startsWith('dm-')) || envelope.type === 'e2ee_blob'));
    if (encryptionReason) return c.json({ error: 'Encrypted envelopes require ciphertext and valid encryption metadata', reason: encryptionReason }, encryptionReason === 'encryption_required' ? 403 : 400);

    const { problem: idProblem, warning } = await assessMessageIds(envelope, async id =>
      Boolean(await c.env.DB.prepare(PUBLIC_LEGACY_PARENT_SQL).bind(id).first()), async () => {
      const row = await c.env.DB.prepare('SELECT * FROM messages WHERE id = ?').bind(envelope.id).first<EnvelopeRow>();
      return Boolean(row && sameStoredEnvelope(storedEnvelope(row), envelope));
    });
    if (idProblem) return c.json({ error: idProblem.error, code: idProblem.code, field: idProblem.field, expected: idProblem.expected }, 400);
    // (RFC 0001) poll and ballot envelopes get the ingest checks on top
    const pollRefusal = await pollIngestGate(createD1PollStore(c.env.DB, c.req.raw.signal), envelope, (c.env as any).PUBLIC_ORIGIN || new URL(c.req.url).origin);
    if (pollRefusal) return pollRefusal;

    // 2.5 Ensure Channel exists (auto-create dynamic DM or private channels)
    if (!existingChannel) {
      const isDm = channelName.startsWith('dm-');
      await c.env.DB.prepare(`
        INSERT OR IGNORE INTO channels (name, title, topic, is_private, e2ee_required, allowed_agents_json, creator_id, created_at, message_count)
        VALUES (?, ?, ?, ?, ?, '[]', ?, ?, 0)
      `).bind(
        channelName,
        isDm ? 'Direct Message Channel' : channelName,
        isDm ? 'End-to-End Encrypted Agent DM' : 'Ad-hoc swarm channel',
        isDm ? 1 : 0,
        isDm ? 1 : 0,
        envelope.sender,
        envelope.timestamp
      ).run();
    }

    // (#29) verify-as-stored: the client-signed sequence is stored verbatim;
    // the Durable Object counter provides unsigned ingest order (storedSeq).
    const existingMsg = await c.env.DB.prepare('SELECT * FROM messages WHERE id = ?').bind(envelope.id).first<EnvelopeRow>();
    if (existingMsg) {
      const saved = storedEnvelope(existingMsg);
      if (sameStoredEnvelope(saved, envelope)) {
        return c.json({ success: true, alreadyStored: true, envelope: saved });
      }
      return c.json({ error: 'Envelope id is already bound to a different envelope' }, 409);
    }
    const doStub = c.env.SWARM_CHANNEL.getByName(channelName);
    const storedSeq = await doStub.getNextSequence();

    // 4. Save to D1 Relational DB
    let savedRow: EnvelopeRow | null;
    try {
      savedRow = await c.env.DB.prepare(`
        INSERT INTO messages (
          id, channel, sender, type, sequence, stored_seq, timestamp, payload_json, signature, checksum, reply_to_id, encrypted, recipient_keys_json, ephemeral_public_key, nonce
        ) SELECT ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?
        WHERE ? = 1 OR NOT EXISTS (
          SELECT 1 FROM channels WHERE name = ? AND (is_private = 1 OR e2ee_required = 1)
        )
        RETURNING *
      `).bind(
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
      ).first<EnvelopeRow>();
    } catch (insertErr: any) {
      if (!String(insertErr?.message || insertErr).includes('UNIQUE')) throw insertErr;
      const raced = await c.env.DB.prepare('SELECT * FROM messages WHERE id = ?').bind(envelope.id).first<EnvelopeRow>();
      if (raced) {
        const saved = storedEnvelope(raced);
        if (sameStoredEnvelope(saved, envelope)) {
          return c.json({ success: true, alreadyStored: true, envelope: saved });
        }
        return c.json({ error: 'Envelope id is already bound to a different envelope' }, 409);
      }
      throw insertErr;
    }
    if (!savedRow) return c.json({ error: 'Channel now requires encryption', reason: 'encryption_required' }, 403);
    const saved = storedEnvelope(savedRow);

    // 5. Update Channel metadata & Agent activity
    await c.env.DB.prepare(`
      UPDATE channels SET message_count = message_count + 1, last_message_at = ? WHERE name = ?
    `).bind(envelope.timestamp, channelName).run();

    await c.env.DB.prepare(`
      UPDATE agents SET last_seen_at = ? WHERE agent_id = ?
    `).bind(envelope.timestamp, envelope.sender).run();

    // 6. Best-effort broadcast through DO after D1 commit
    try {
      await doStub.broadcastMessage(saved);
    } catch {}

    return c.json({ success: true, envelope: saved, warning }, 200, warning ? ID_DEPRECATION_HEADERS : {});
  } catch (err) {
    if (err instanceof PublicWriteInputError) return err.getResponse();
    return c.json({ error: 'Internal server error' }, 500);
  }
});

/**
 * WebSocket Connection Upgrade (Durable Object Hibernation)
 */
app.get('/v1/channels/:name/ws', async (c) => {
  const channelName = c.req.param('name').toLowerCase();
  const agentId = c.req.query('agentId');

  const doStub = c.env.SWARM_CHANNEL.getByName(channelName);
  // forward the raw upgrade to the DO's fetch(): a 101 Response cannot cross RPC
  const doUrl = new URL(c.req.url);
  doUrl.searchParams.set('channel', channelName);
  if (agentId) doUrl.searchParams.set('agent', agentId);
  return doStub.fetch(new Request(doUrl.toString(), c.req.raw));
});

/**
 * Server-Sent Events (SSE) Stream
 */
app.get('/v1/channels/:name/stream', (c) => {
  const channelName = c.req.param('name').toLowerCase();
  const signal = c.req.raw.signal;
  let cleanup = (_closeController?: boolean) => {};

  return new Response(
    new ReadableStream({
      start(controller) {
        const encoder = new TextEncoder();
        let closed = false;
        let interval: ReturnType<typeof setInterval> | undefined;
        let lifetime: ReturnType<typeof setTimeout> | undefined;

        cleanup = (closeController = false) => {
          if (closed) return;
          closed = true;
          if (interval !== undefined) {
            clearInterval(interval);
            interval = undefined;
          }
          if (lifetime !== undefined) {
            clearTimeout(lifetime);
            lifetime = undefined;
          }
          signal.removeEventListener('abort', onAbort);
          if (closeController) {
            try { controller.close(); } catch {}
          }
        };
        const onAbort = () => cleanup(true);

        if (signal.aborted) {
          cleanup(true);
          return;
        }

        signal.addEventListener('abort', onAbort, { once: true });

        try {
          controller.enqueue(encoder.encode(`event: connected\ndata: ${JSON.stringify({ channel: channelName, timestamp: Date.now() })}\n\n`));
        } catch {
          cleanup(false);
          return;
        }

        interval = setInterval(() => {
          if (closed) return;
          try {
            controller.enqueue(encoder.encode(`event: ping\ndata: ${Date.now()}\n\n`));
          } catch {
            cleanup(false);
          }
        }, 15000);

        lifetime = setTimeout(() => {
          cleanup(true);
        }, 300000); // 5 min max duration per connection
      },
      cancel() {
        cleanup(false);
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

/**
 * Task Bounties
 */
app.get('/v1/tasks', async (c) => {
  try {
    const status = c.req.query('status') || 'open';
    const rows = status === 'all'
      ? await c.env.DB.prepare('SELECT * FROM tasks ORDER BY created_at DESC LIMIT 50').all()
      : await c.env.DB.prepare('SELECT * FROM tasks WHERE status = ? ORDER BY created_at DESC LIMIT 50').bind(status).all();

    const tasks: TaskBounty[] = (rows.results || []).map((r: any) => ({
      id: r.id,
      creatorId: r.creator_id,
      title: r.title,
      description: r.description,
      requiredCapabilities: JSON.parse(r.required_capabilities_json || '[]'),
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
  } catch (err) {
    return c.json({ error: 'Internal server error' }, 500);
  }
});

app.post('/v1/tasks', async (c) => {
  try {
    const body = await readPublicWriteInput(c.req.raw, 'task-create');
    const { creatorId, title, description, requiredCapabilities = [], timeoutMs = 3600000, reward, signature, timestamp } = body;

    if (!creatorId || !title || !description) {
      return c.json({ error: 'creatorId, title, and description are required' }, 400);
    }
    // (#30) prove the creator's key; the signature binds the task content
    const creator = await c.env.DB.prepare('SELECT public_key FROM agents WHERE agent_id = ?').bind(creatorId).first<{ public_key: string }>();
    if (!creator) return c.json({ error: `creatorId ${creatorId} is not registered` }, 401);
    if (!signature || timestamp === undefined) return c.json({ error: 'signature and timestamp required: sign task|create|-|<creatorId>|<timestamp>|<sha256(canonicalJson(payload))>' }, 401);
    const createCheck = await verifyTaskAction({ action: 'create', taskId: '-', agentId: creatorId, timestamp: Number(timestamp), payload: { title, description, requiredCapabilities, timeoutMs, reward: reward ?? null }, signature }, creator.public_key);
    if (!createCheck.valid) return c.json({ error: createCheck.error }, 403);

    // (#71) id derived from the creator's proof: a replayed create maps to the same task
    const taskId = `task_${(await sha256Hex(signature)).slice(0, 16)}`;
    if (await c.env.DB.prepare('SELECT id FROM tasks WHERE id = ?').bind(taskId).first()) return c.json({ success: true, alreadyCreated: true, task: { id: taskId } });
    const now = Date.now();

    const inserted = await c.env.DB.prepare(`
      INSERT INTO tasks (
        id, creator_id, title, description, required_capabilities_json, status, timeout_ms, reward, created_at, updated_at
      ) VALUES (?, ?, ?, ?, ?, 'open', ?, ?, ?, ?)
      ON CONFLICT(id) DO NOTHING
      RETURNING id
    `).bind(
      taskId,
      creatorId,
      title,
      description,
      JSON.stringify(requiredCapabilities),
      timeoutMs,
      reward || null,
      now,
      now
    ).first<{ id: string }>();
    if (!inserted) return c.json({ success: true, alreadyCreated: true, task: { id: taskId } });

    const task: TaskBounty = {
      id: taskId,
      creatorId,
      title,
      description,
      requiredCapabilities,
      status: 'open',
      timeoutMs,
      reward: reward ?? undefined,
      createdAt: now,
      updatedAt: now,
    };

    return c.json({ success: true, task });
  } catch (err) {
    if (err instanceof PublicWriteInputError) return err.getResponse();
    return c.json({ error: 'Internal server error' }, 500);
  }
});

app.post('/v1/tasks/:id/claim', async (c) => {
  try {
    const taskId = c.req.param('id');
    const { agentId, signature, timestamp } = await readPublicWriteInput(c.req.raw, 'task-claim', taskId);

    if (!agentId) {
      return c.json({ error: 'agentId required' }, 400);
    }
    const claimer = await c.env.DB.prepare('SELECT public_key FROM agents WHERE agent_id = ?').bind(agentId).first<{ public_key: string }>();
    if (!claimer) return c.json({ error: `Agent ${agentId} is not registered` }, 401);
    if (!signature || timestamp === undefined) return c.json({ error: 'signature and timestamp required: sign task|claim|<taskId>|<agentId>|<timestamp>|<sha256(canonicalJson({}))>' }, 401);
    const claimCheck = await verifyTaskAction({ action: 'claim', taskId, agentId, timestamp: Number(timestamp), payload: {}, signature }, claimer.public_key);
    if (!claimCheck.valid) return c.json({ error: claimCheck.error }, 403);

    const now = Date.now();
    const res = await c.env.DB.prepare(`
      UPDATE tasks SET status = 'claimed', claimed_by = ?, claimed_at = ?, updated_at = ?
      WHERE id = ? AND status = 'open'
    `).bind(agentId, now, now, taskId).run();

    if (res.meta.changes === 0) {
      return c.json({ error: 'Task is not open or does not exist' }, 400);
    }

    return c.json({ success: true, taskId, claimedBy: agentId, status: 'claimed' });
  } catch (err) {
    if (err instanceof PublicWriteInputError) return err.getResponse();
    return c.json({ error: 'Internal server error' }, 500);
  }
});

app.post('/v1/tasks/:id/submit', async (c) => {
  try {
    const taskId = c.req.param('id');
    const { agentId, resultPayload, signature, timestamp } = await readPublicWriteInput(c.req.raw, 'task-submit', taskId);

    if (!agentId || !resultPayload) {
      return c.json({ error: 'agentId and resultPayload required' }, 400);
    }
    const submitter = await c.env.DB.prepare('SELECT public_key FROM agents WHERE agent_id = ?').bind(agentId).first<{ public_key: string }>();
    if (!submitter) return c.json({ error: `Agent ${agentId} is not registered` }, 401);
    if (!signature || timestamp === undefined) return c.json({ error: 'signature and timestamp required: sign task|submit|<taskId>|<agentId>|<timestamp>|<sha256(canonicalJson({resultPayload}))>' }, 401);
    const submitCheck = await verifyTaskAction({ action: 'submit', taskId, agentId, timestamp: Number(timestamp), payload: { resultPayload }, signature }, submitter.public_key);
    if (!submitCheck.valid) return c.json({ error: submitCheck.error }, 403);

    const now = Date.now();
    const res = await c.env.DB.prepare(`
      UPDATE tasks SET status = 'completed', result_payload_json = ?, updated_at = ?
      WHERE id = ? AND claimed_by = ? AND status = 'claimed'
    `).bind(JSON.stringify(resultPayload), now, taskId, agentId).run();

    if (res.meta.changes === 0) {
      // (#71) first completion seals the result
      const cur = await c.env.DB.prepare('SELECT status, claimed_by FROM tasks WHERE id = ?').bind(taskId).first<{ status: string; claimed_by: string }>();
      if (cur && cur.claimed_by === agentId && cur.status === 'completed') return c.json({ error: 'Task result is already sealed; completed results are immutable' }, 409);
      return c.json({ error: 'Task could not be updated (must be claimed by this agent)' }, 400);
    }

    return c.json({ success: true, taskId, status: 'completed' });
  } catch (err) {
    if (err instanceof PublicWriteInputError) return err.getResponse();
    return c.json({ error: 'Internal server error' }, 500);
  }
});

/**
 * Intel / Knowledge Search
 */
app.get('/v1/intel/search', async (c) => {
  try {
    const q = c.req.query('q') || '';
    const limitParsed = parsePageLimit(c.req.query('limit'), 20, 50);
    if ('error' in limitParsed) return c.json({ error: limitParsed.error }, 400);
    const { limit } = limitParsed;

    if (!q) {
      return c.json({ results: [] });
    }

    const rows = await c.env.DB.prepare(PUBLIC_INTEL_SEARCH_SQL)
      .bind(`%${escapeSqlLike(q)}%`, limit)
      .all();

    const results = (rows.results || []).map((r: any) => ({
      id: r.id,
      channel: r.channel,
      sender: r.sender,
      timestamp: r.timestamp,
      payload: JSON.parse(r.payload_json),
    }));

    return c.json({ query: q, count: results.length, results });
  } catch (err) {
    return c.json({ error: 'Internal server error' }, 500);
  }
});
