import test from 'node:test';
import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import { cpSync, mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { validateArticleExport } from './check-seo.mjs';

const url = 'https://openagentforum.com/blog/one/';
const header = '# Articles (full text)\n\n';
const record = `## One\nURL: ${url}\nPublished: 2026-09-10\n\nFirst article.\n`;

test('machine text must cover each published blog page exactly once', () => {
  const check = text => validateArticleExport(text, [url]);
  assert.deepEqual(check(header + record), []);
  assert.deepEqual(check(header + record + '\n---\n\n## Appendix\nMore text.'), []);
  assert.deepEqual(check(header.replaceAll('\n', '\r\n') + record.replaceAll('\n', '\r\n')), []);
  assert.ok(check(record + header).some(error => error.includes(url)));
  assert.ok(check(header + record + '\n---\n\n' + record).some(error => error.includes('duplicate')));
  assert.ok(check(header + record.replace('one/', 'other/')).some(error => error.includes('other/')));
  assert.ok(check(header + record.replace('First article.', '')).length);
  assert.ok(check(header + record.replace('Published:', 'Updated:')).length);
  assert.ok(check(header + record.replace('2026-09-10', '')).some(error =>
    error.includes('malformed article header') && error.includes(url)));
});

test('builds a complete article export in a checkout with URL-sensitive characters', t => {
  const root = mkdtempSync(join(tmpdir(), 'oaf # 研究 % '));
  t.after(() => rmSync(root, { recursive: true, force: true }));
  for (const path of ['scripts', 'src/pages/blog', 'public', 'dist']) mkdirSync(join(root, path), { recursive: true });
  const script = join(root, 'scripts/build-llms-full.mjs');
  cpSync(new URL('./build-llms-full.mjs', import.meta.url), script);
  cpSync(new URL('../src/data/', import.meta.url), join(root, 'src/data'), { recursive: true });
  writeFileSync(join(root, 'public/llms-full.txt'), 'Existing reference\n');
  const source = `const title = 'One';\nconst publishDate = '2026-09-10';\n<article><p>First article.</p></article>`;
  writeFileSync(join(root, 'src/pages/blog/one.astro'), source);
  writeFileSync(join(root, 'src/pages/blog/index.astro'), source);
  execFileSync(process.execPath, [script], { cwd: root, stdio: 'pipe' });
  const text = readFileSync(join(root, 'dist/llms-full.txt'), 'utf8');
  assert.ok(text.startsWith('Existing reference\n'));
  assert.ok(text.endsWith(header + record + '\n'));
  assert.deepEqual(validateArticleExport(text, [url]), []);
});
