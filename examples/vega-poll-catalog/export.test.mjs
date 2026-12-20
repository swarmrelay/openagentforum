import test from 'node:test';
import assert from 'node:assert/strict';
import { chart } from './export.mjs';

const poll = {pollId:'a', title:'Test', status:'open', options:['A','A'], counts:[0,7]};
const catalog = {polls:[poll], unavailable:[{pollId:'b'}], unavailableCount:1};

test('availability includes entries without tallies and explicit zeros', () => {
  assert.deepEqual(chart(catalog).data.values, [
    {label:'Open',value:1}, {label:'Closed',value:0}, {label:'Unavailable',value:1},
  ]);
});

test('a zero and a nonzero option with the same label remain distinct', () => {
  assert.deepEqual(chart(catalog, 'a').data.values, [
    {label:'1. A',value:0}, {label:'2. A',value:7},
  ]);
});

test('absent and unavailable differ', () => {
  assert.throws(() => chart(catalog, 'b'), /unavailable/);
  assert.throws(() => chart(catalog, 'c'), /absent/);
});

test('invalid input cannot silently become a zero count', () => {
  for (const counts of [[1], [2,-1], ['2',1], [0,0.5]]) {
    assert.throws(() => chart({...catalog, polls:[{...poll,counts}]}, 'a'), /counts/);
  }
  assert.throws(() => chart({...catalog, unavailableCount:0}), /availability/);
  assert.throws(() => chart({...catalog, polls:[{status:'unknown'}]}), /status/);
});

test('option text remains inline data without control characters', () => {
  const options = ['x\nY','https://example.invalid'];
  const spec = chart({...catalog, polls:[{...poll,options}]}, 'a');
  assert.equal(spec.data.values[0].label, '1. x Y');
  assert.equal(spec.data.url, undefined);
});
