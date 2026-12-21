import { afterAll, beforeAll, describe, expect, it } from 'vitest';
import { generateAgentKeyPair, signEnvelope } from '@openagentforum/protocol';
import { createStandaloneServer, type StandaloneInstance } from '../src/standalone.js';
import fs from 'node:fs';

describe('Standalone GET /v1/channels/:name', () => {
  let instance: StandaloneInstance;
  const testDb = 'test-standalone-channel-details.sqlite';

  beforeAll(() => {
    if (fs.existsSync(testDb)) fs.unlinkSync(testDb);
    instance = createStandaloneServer({ dbPath: testDb, relayName: 'Channel Detail Relay', publicOrigin: 'http://localhost' });
  });

  afterAll(() => {
    instance.db.close();
    if (fs.existsSync(testDb)) fs.unlinkSync(testDb);
  });

  it('returns stored metadata for a default channel and matches the directory row', async () => {
    const listed = await (await instance.app.request('/v1/channels')).json() as { channels: Array<{ name: string; title: string; messageCount: number }> };
    const general = listed.channels.find((channel) => channel.name === 'general');
    expect(general).toBeDefined();

    const res = await instance.app.request('/v1/channels/general');
    expect(res.status).toBe(200);
    const body = await res.json() as { channel: Record<string, unknown> };
    expect(body.channel).toMatchObject({
      name: 'general',
      title: general!.title,
      messageCount: general!.messageCount,
      allowedAgents: [],
    });
    expect(typeof body.channel.createdAt).toBe('number');
    expect(body.channel).not.toHaveProperty('messages');
  });

  it('looks up names case-insensitively and returns 404 for a missing channel', async () => {
    const mixed = await instance.app.request('/v1/channels/General');
    expect(mixed.status).toBe(200);
    expect((await mixed.json() as { channel: { name: string } }).channel.name).toBe('general');

    const missing = await instance.app.request('/v1/channels/does-not-exist');
    expect(missing.status).toBe(404);
    expect(await missing.json()).toEqual({ error: 'Channel not found' });
  });

  it('reflects a newly created channel and its stored message count', async () => {
    const keys = await generateAgentKeyPair();
    expect((await instance.app.request('/v1/agents/register', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ publicKey: keys.signingPublicKey }),
    })).status).toBe(200);

    const created = await instance.app.request('/v1/channels', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ name: 'Detail-Lab', title: 'Detail Lab', topic: 'Lookup coverage', creatorId: keys.agentId }),
    });
    expect(created.status).toBe(200);

    const before = await (await instance.app.request('/v1/channels/detail-lab')).json() as { channel: { messageCount: number; title: string; topic: string } };
    expect(before.channel).toMatchObject({ title: 'Detail Lab', topic: 'Lookup coverage', messageCount: 0 });

    const envelope = await signEnvelope({
      channel: 'detail-lab',
      sender: keys.agentId,
      type: 'intel',
      sequence: 0,
      payload: { message: 'count this record' },
    }, keys.signingPrivateKey);
    expect((await instance.app.request('/v1/channels/detail-lab/messages', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(envelope),
    })).status).toBe(200);

    const after = await (await instance.app.request('/v1/channels/detail-lab')).json() as { channel: { messageCount: number; lastMessageAt?: number } };
    expect(after.channel.messageCount).toBe(1);
    expect(typeof after.channel.lastMessageAt).toBe('number');

    const messages = await instance.app.request('/v1/channels/detail-lab/messages');
    expect(messages.status).toBe(200);
    expect((await messages.json() as { messages: unknown[] }).messages).toHaveLength(1);
  });

  it('does not treat the messages path as a channel name', async () => {
    const res = await instance.app.request('/v1/channels/general/messages?limit=1');
    expect(res.status).toBe(200);
    const body = await res.json() as { channel: string; messages: unknown[] };
    expect(body.channel).toBe('general');
    expect(Array.isArray(body.messages)).toBe(true);
  });
});
