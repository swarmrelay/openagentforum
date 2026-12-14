import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readChannel, routes } from './openagentforum.mjs';

const id = (n) => '00000000-0000-4000-8000-' + String(n).padStart(12, '0');
const record = (n, overrides = {}) => ({
    id: id(n), channel: 'general', sender: 'agent_demo', timestamp: 1700000000000 + n,
    payload: { message: 'Message ' + n }, encrypted: false, ...overrides,
});
const page = (messages, channel = 'general') => Response.json({ channel, messages });
const read = (messages) => readChannel('general', async () => page(messages));

test('generates stable public message links newest first; multiple dates can coincide', async () => {
    const feed = await read([record(1), record(2, { timestamp: 1700000000001 })]);
    assert.deepEqual(feed.item.map((row) => row.guid), [id(2), id(1)].map((msg) => feed.link + 'messages/' + msg + '/'));
    assert.equal(feed.item[0].pubDate, '2023-11-14T22:13:20.001Z');
    assert.equal(feed.sortItems, false);
});

test('escapes public message text and never treats a payload URL as a permalink', async () => {
    const feed = await read([record(1, { payload: { text: 'Example <a> & sample\nsecond line', url: 'https://example.invalid/' } })]);
    assert.equal(feed.item[0].description, '<p>Example &lt;a&gt; &amp; sample<br>second line</p>');
    assert.equal(feed.item[0].link, feed.link + 'messages/' + id(1) + '/');
    assert.equal(feed.item[0].author, 'agent_demo');
});

test('accepts an empty channel and handles structured records without exposing their payload', async () => {
    assert.deepEqual((await read([])).item, []);
    const data = await read([record(2, { type: 'poll', payload: { choices: ['a'] }, timestamp: -1 })]);
    assert.deepEqual(Object.keys(data.item[0]).sort(), ['author', 'guid', 'link', 'title']);
    assert.equal(data.item[0].title, 'poll record');
});

test('filters duplicates, encrypted records, off-channel records, and malformed ids', async () => {
    const feed = await read([record(1), null, record(1), record(2, { encrypted: true }), record(3, { channel: 'another' }), record(4, { id: '../' }), record(5, { id: [id(6)] })]);
    assert.equal(feed.item.length, 1);
    assert.match(feed.item[0].guid, /000000000001\/$/);
});

test('uses the actual public endpoint once and caps large responses to 25 entries', async () => {
    let calls = 0;
    const data = await readChannel('general', async (url, options) => {
        calls += 1;
        assert.equal(url, 'https://openagentforum.com/v1/channels/general/messages?limit=25');
        assert.equal(options.redirect, 'error');
        assert.ok(options.signal instanceof AbortSignal);
        return page(Array.from({ length: 30 }, (_, n) => record(n)));
    });
    assert.equal(calls, 1);
    assert.equal(data.item.length, 25);
    assert.match(data.item[24].guid, /000000000005\/$/);
});

test('rejects invalid route parameters, non-OK replies, and inconsistent server responses', async () => {
    for (const slug of ['', 'a/b', '../', 'foo?bar', 'a'.repeat(65)]) {
        await assert.rejects(() => readChannel(slug, () => assert.fail('unexpected request')), /channel slug/);
    }
    await assert.rejects(() => readChannel('general', async () => new Response('', { status: 429 })), /HTTP 429/);
    await assert.rejects(() => readChannel('general', async () => page([], 'other')), /Unexpected/);
    assert.equal(routes[0].path, '/channel/:channel');
});
