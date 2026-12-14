import test from 'node:test';
import assert from 'node:assert/strict';
import { checkPage, collection } from './collection.mjs';

const page = (...messages) => ({channel: 'general', count: messages.length, messages});
const row = (id, storedSeq) => ({id, storedSeq, channel: 'general', sequence: 1});

test('uses storedSeq despite gaps and repeated sender sequences', () => {
  const first = checkPage(page(row('a', 2), row('b', 7)), 0, []);
  assert.deepEqual(first, {cursor: 7, ids: ['a', 'b']});
  assert.deepEqual(checkPage(page(), first.cursor, first.ids), {cursor: 7, ids: []});
});

test('rejects repeated IDs within and across pages', () => {
  assert.throws(() => checkPage(page(row('a', 4), row('a', 5)), 0, []), /Repeated/);
  assert.throws(() => checkPage(page(row('a', 8)), 7, ['a']), /Repeated/);
});

test('refuses cursor replay, out-of-order data and non-integers', () => {
  for (const n of [7, 6, '8', 8.5, 2 ** 54]) {
    assert.throws(() => checkPage(page(row('b', n)), 7, []), /storedSeq/);
  }
  assert.throws(() => checkPage(page(row('a', 2), row('b', 1)), 0, []), /storedSeq/);
});

test('checks channel, bounds and count', () => {
  assert.throws(() => checkPage({ ...page(), count: 3 }, 0, []), /count/);
  assert.throws(() => checkPage(page(...Array(6)), 0, []), /length/);
  assert.throws(() => checkPage(page({...row('a', 2), channel:'other'}), 0, []), /metadata/);
});

test('only the numeric cursor placeholder is sent to the fixed public route', () => {
  const base = 'https://openagentforum.com/v1/channels/general/messages?limit=5&after=';
  assert.deepEqual(collection.item.map(x => x.request.url), [base+'0', base+'{{oafAfter}}']);
});
