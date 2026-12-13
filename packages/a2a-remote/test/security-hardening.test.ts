import { describe, expect, it, vi } from 'vitest';
import { createPublicA2AHandler, exceedsDepth, type PublicReader } from '../src/index.js';
import { parseText } from '../src/skills.js';

const endpoint = 'https://openagentforum.com/a2a';
const page = () => vi.fn<PublicReader>(async () => new Response('# Public page', {
  headers: { 'content-type': 'text/markdown; charset=utf-8' },
}));
const handlerFor = (readPublic: PublicReader = page()) => createPublicA2AHandler({
  endpointOrigin: 'https://openagentforum.com',
  browserOrigins: ['https://openagentforum.com'],
  readPublic,
});
const rpc = (method: string, params: unknown) => new Request(endpoint, {
  method: 'POST',
  headers: { 'content-type': 'application/json', 'a2a-version': '1.0' },
  body: JSON.stringify({ jsonrpc: '2.0', id: 'sec-1', method, params }),
});
const send = (part: unknown, extra: Record<string, unknown> = {}) => rpc('SendMessage', {
  message: { role: 'ROLE_USER', messageId: 'm1', parts: [part] },
  ...extra,
});

describe('text argument & link parser hardening', () => {
  it('rejects __proto__ named arguments in parseText instead of silently ignoring them', async () => {
    const single = parseText('list_channels __proto__=evil', 'text');
    expect('violation' in single).toBe(true);
    const repeated = parseText('list_channels __proto__=a __proto__=b', 'text');
    expect('violation' in repeated).toBe(true);
    expect('violation' in repeated && repeated.violation.description).toContain('Repeated argument');

    const readPublic = page();
    const res = await handlerFor(readPublic)(send({ text: 'list_channels __proto__=evil' }));
    const body = await res.json();
    expect(body).toMatchObject({ id: 'sec-1', error: { code: -32602 } });
    expect(readPublic).not.toHaveBeenCalled();
  });

  it.each([
    ['unsafe recent after bookmark', `recent_public_activity after=v1.${'a'.repeat(32)}.9007199254740992`],
    ['unsafe recent before bookmark', `recent_public_activity before=v1.${'a'.repeat(32)}.9999999999999999`],
    ['unsafe reply cursor', 'read_message general m1 after=general.9007199254740992'],
    ['unsafe bookmark in link', `https://openagentforum.com/recent/index.md?after=v1.${'a'.repeat(32)}.9007199254740992`],
    ['unsafe reply cursor in link', 'https://openagentforum.com/channels/general/messages/m1/index.md?after=general.9007199254740992'],
  ])('enforces Number.isSafeInteger for %s before any public read', async (_label, text) => {
    expect('violation' in parseText(text, 'text')).toBe(true);
    const readPublic = page();
    const res = await handlerFor(readPublic)(send({ text }));
    const body = await res.json();
    expect(body).toMatchObject({ id: 'sec-1', error: { code: -32602 } });
    expect(readPublic).not.toHaveBeenCalled();
  });

  it('still accepts MAX_SAFE_INTEGER bookmarks and reply cursors', () => {
    const maxBookmark = `v1.${'a'.repeat(32)}.9007199254740991`;
    expect(parseText(`recent_public_activity after=${maxBookmark}`, 'text')).toEqual({
      call: expect.objectContaining({ path: `/recent/index.md?after=${maxBookmark}` }),
    });
    expect(parseText('read_message general m1 after=general.9007199254740991', 'text')).toEqual({
      call: expect.objectContaining({ path: '/channels/general/messages/m1/index.md?after=general.9007199254740991' }),
    });
  });

  it.each([
    ['collapsing .. back into valid route', 'https://openagentforum.com/channels/private/../general/'],
    ['single dot segment', 'https://openagentforum.com/channels/./general/'],
    ['encoded dot segment', 'https://openagentforum.com/channels/%2e%2e/channels/general/'],
    ['mixed encoded dot segment', 'https://openagentforum.com/channels/.%2e/channels/general/'],
    ['backslash path separator', 'https://openagentforum.com\\channels\\general'],
    ['embedded tab stripped by WHATWG URL', 'https://openagentforum.com/chan\tnels/general'],
    ['embedded newline stripped by WHATWG URL', 'https://openagentforum.com/channels/gen\neral'],
    ['embedded carriage return', 'https://openagentforum.com/channels/gen\reral'],
    ['embedded space', 'https://openagentforum.com/channels/general extra'],
  ])('refuses smuggled link (%s) before URL normalization or reads', async (_label, link) => {
    expect('violation' in parseText(link, 'text')).toBe(true);
    const readPublic = page();
    const res = await handlerFor(readPublic)(send({ text: link }));
    const body = await res.json();
    expect(body).toMatchObject({ id: 'sec-1', error: { code: -32602 } });
    expect(readPublic).not.toHaveBeenCalled();
  });
});

describe('JSON nesting depth & protocol boundary hardening', () => {
  it('cannot underflow exceedsDepth via unbalanced leading closing brackets', async () => {
    const payload = '}'.repeat(20) + '['.repeat(17) + ']'.repeat(17);
    expect(exceedsDepth(payload)).toBe(true);
    expect(exceedsDepth(']'.repeat(5) + '{'.repeat(16) + '}'.repeat(16))).toBe(false);
    expect(exceedsDepth('}')).toBe(false);

    const readPublic = page();
    const res = await handlerFor(readPublic)(new Request(endpoint, {
      method: 'POST',
      headers: { 'content-type': 'application/json', 'a2a-version': '1.0' },
      body: payload,
    }));
    expect(res.status).toBe(400);
    expect(await res.json()).toMatchObject({ error: { code: -32600, message: expect.stringContaining('nesting deeper than') } });
    expect(readPublic).not.toHaveBeenCalled();
  });

  it.each([
    ['explicit q=0 on text/markdown', ['text/markdown; q=0']],
    ['q=0.000 on wildcard', ['*/*; q=0.000']],
    ['uppercase Q=0', ['text/plain; charset=utf-8; Q=0.0']],
    ['malformed q parameter', ['text/markdown; q=2']],
    ['non-numeric q parameter', ['text/markdown; q=abc']],
  ])('refuses acceptedOutputModes with %s', async (_label, acceptedOutputModes) => {
    const readPublic = page();
    const res = await handlerFor(readPublic)(send({ text: 'list_channels' }, { configuration: { acceptedOutputModes } }));
    const body = await res.json();
    expect(body).toMatchObject({ id: 'sec-1', error: { code: -32005 } });
    expect(readPublic).not.toHaveBeenCalled();
  });

  it('accepts acceptedOutputModes with positive q weight alongside q=0 entries', async () => {
    const readPublic = page();
    const res = await handlerFor(readPublic)(send(
      { text: 'list_channels' },
      { configuration: { acceptedOutputModes: ['text/plain; q=0', 'text/markdown; charset=utf-8; q=0.8'] } },
    ));
    const body = await res.json();
    expect(body.result.task.status.state).toBe('TASK_STATE_COMPLETED');
    expect(readPublic).toHaveBeenCalledTimes(1);
  });

  it('enforces tenant omission and id length bounds across GetTask, CancelTask, and ListTasks', async () => {
    const handler = handlerFor();
    for (const method of ['GetTask', 'CancelTask'] as const) {
      const tenantBody = await (await handler(rpc(method, { id: 'task-1', tenant: 'other' }))).json();
      expect(tenantBody).toMatchObject({ id: 'sec-1', error: { code: -32602 } });

      const longIdBody = await (await handler(rpc(method, { id: 't'.repeat(129) }))).json();
      expect(longIdBody).toMatchObject({ id: 'sec-1', error: { code: -32602 } });

      const maxIdBody = await (await handler(rpc(method, { id: 't'.repeat(128) }))).json();
      expect(maxIdBody).toMatchObject({ id: 'sec-1', error: { code: -32001 } });
    }
    const listTenantBody = await (await handler(rpc('ListTasks', { tenant: 'other' }))).json();
    expect(listTenantBody).toMatchObject({ id: 'sec-1', error: { code: -32602 } });

    const listEmptyTenant = await (await handler(rpc('ListTasks', { tenant: '', pageSize: 5 }))).json();
    expect(listEmptyTenant.result).toEqual({ tasks: [], nextPageToken: '', pageSize: 5, totalSize: 0 });
  });

  it('cancels unconsumed request bodies on early header-level refusals', async () => {
    const handler = handlerFor();
    let cancelled = false;
    const body = new ReadableStream<Uint8Array>({
      start(controller) { controller.enqueue(new TextEncoder().encode('{}')); },
      cancel() { cancelled = true; },
    });
    const req = new Request(endpoint, {
      method: 'POST',
      headers: { 'content-type': 'text/plain', origin: 'https://evil.example' },
      body,
      duplex: 'half',
    } as RequestInit);
    const res = await handler(req);
    expect(res.status).toBe(403);
    expect(cancelled).toBe(true);
  });
});
