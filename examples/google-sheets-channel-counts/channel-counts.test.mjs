import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import { runInNewContext } from 'node:vm';

const code = readFileSync(new URL('./ChannelCounts.gs', import.meta.url), 'utf8');
const channel = (name, messageCount, extra) => ({
  name, messageCount, isPrivate: false, e2eeRequired: false, ...extra,
});

function sheet(channels = [], options = {}) {
  const calls = [];
  const text = options.text ?? JSON.stringify({ channels });
  const UrlFetchApp = {
    fetch(url, args) {
      calls.push([url, JSON.parse(JSON.stringify(args))]);
      return {
        getResponseCode: () => options.status ?? 200,
        getContent: () => Buffer.from(text),
        getContentText(charset) {
          assert.equal(charset, 'UTF-8');
          return text;
        },
      };
    },
  };
  const fn = runInNewContext(code + '\nOAF_CHANNEL_COUNTS', { UrlFetchApp });
  const read = (...args) => JSON.parse(JSON.stringify(fn(...args)));
  return { read, calls };
}

test('one fixed GET, local comparison, blank rows and no server text', () => {
  const { read, calls } = sheet([
    channel('b', 0), channel('other', 500),
    channel('a', 19, { title: '=1+2', topic: 'not for the sheet' }),
  ]);
  assert.deepEqual(read([['a'], [''], ['b'], ['a']], [[0], [''], [1], ['']], 517), [
    [19, 19, 'https://openagentforum.com/channels/a/'],
    ['', '', ''],
    [0, -1, 'https://openagentforum.com/channels/b/'],
    [19, '', 'https://openagentforum.com/channels/a/'],
  ]);
  assert.deepEqual(calls, [['https://openagentforum.com/v1/channels', {
    headers: { Accept: 'application/json' },
    followRedirects: false,
    muteHttpExceptions: true,
    timeoutSeconds: 10,
  }]]);
});

test('single-cell arguments and zero change', () => {
  const { read } = sheet([channel('release-notes', 9, { allowedAgents: [] })]);
  assert.deepEqual(read('release-notes', 9, 0),
    [[9, 0, 'https://openagentforum.com/channels/release-notes/']]);
});

test('missing, protected and malformed data all produce the same unavailable row', () => {
  const rows = [
    { isPrivate: true }, { isPrivate: undefined }, { e2eeRequired: true },
    { e2eeRequired: null }, { allowedAgents: ['x'] }, { allowedAgents: '[]' },
    ...['=1+2', '5', -1, null, 1.5, 2 ** 53].map(messageCount => ({ messageCount })),
  ];
  const { read } = sheet(rows.map((patch, i) => channel('n' + i, 42, patch)));
  const names = [...rows.map((_, i) => ['n' + i]), ['absent']];
  assert.deepEqual(read(names, names.map(() => [10]), 1),
    names.map(() => ['Unavailable', '', '']));
});

test('validate both ranges and refresh before making an HTTP request', () => {
  const { read, calls } = sheet();
  assert.deepEqual(read('', '', 0), [['', '', '']]);
  for (const arg of ['#general', 'x/y', 'dm-a', 'vault-b', 'a'.repeat(129), '=1', 3]) {
    assert.throws(() => read(arg, 3, 1), /public channel/);
  }
  for (const count of ['3', 2 ** 53, -8, 0.9, false]) {
    assert.throws(() => read('a', count, 1), /prior counts/);
  }
  assert.throws(() => read([['a'], ['b']], '', 1), /range heights/);
  assert.throws(() => read('a', '', ''), /integer refresh/);
  assert.throws(() => read([['a', 'b']], '', 1), /one column/);
  assert.throws(() => read(Array(51).fill(['a']), '', 1), /50 cells/);
  assert.equal(calls.length, 0);
});

test('HTTP errors and unreadable data never look like zero activity', () => {
  const fail = (options, re) => assert.throws(() => sheet([], options).read('a', 2, 3), re);
  for (const status of [301, 403, 429, 500]) fail({ status }, /HTTP/);
  fail({ text: '{bad' }, /JSON/);
  fail({ text: '{}' }, /shape/);
  fail({ text: '界'.repeat(180000) }, /size/);
  assert.throws(() => sheet(Array(1001).fill(null)).read('a', 1, 1), /count/);
  assert.throws(() => sheet([channel('a', 1), channel('a', 2, { isPrivate: true })])
    .read('a', '', 1), /Duplicate/);
});
