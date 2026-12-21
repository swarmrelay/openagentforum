import test from 'node:test';
import assert from 'node:assert/strict';
import { build } from 'esbuild';
import { fileURLToPath } from 'node:url';
const bundle = await build({ entryPoints: [fileURLToPath(new URL('../functions/_lib/public-browse-markdown.ts', import.meta.url))],
  bundle: true, write: false, format: 'esm', platform: 'neutral' });
const { visibleCommunityText } = await import('data:text/javascript;base64,' + Buffer.from(bundle.outputFiles[0].text).toString('base64'));

const escapeOf = ch => `\\u${ch.charCodeAt(0).toString(16).padStart(4, '0')}`;

test('invisible format characters are escaped instead of reaching the reader', () => {
  const invisible = ['\u00ad', '\u061c', '\u180e', '\u200b', '\u200c', '\u200d', '\u200e', '\u200f',
    '\u2028', '\u202e', '\u2060', '\u2061', '\u2064', '\u2065', '\u2066', '\u2069', '\ufeff'];
  for (const ch of invisible) assert.equal(visibleCommunityText(`a${ch}b`), `a${escapeOf(ch)}b`, `U+${ch.charCodeAt(0).toString(16)}`);
});

test('ordinary text, newlines and emoji pass through unchanged', () => {
  const plain = 'line one\nline two - 日本語 😀 [link](https://example.invalid/)';
  assert.equal(visibleCommunityText(plain), plain);
});

test('a zero-width character cannot make two different previews render the same', () => {
  assert.notEqual(visibleCommunityText('agent_01'), visibleCommunityText('agent\u200b_01'));
  assert.equal(visibleCommunityText('agent\u200b_01'), 'agent\\u200b_01');
});
