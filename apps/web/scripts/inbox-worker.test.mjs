import assert from 'node:assert/strict';
import { before, after, test } from 'node:test';
import { readFile, mkdtemp, rm } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { build } from 'esbuild';
import { Miniflare } from 'miniflare';
import workerd from 'workerd';

let mf, worker, scratch;
let outbound = 0;
const previousRuntime = process.env.MINIFLARE_WORKERD_PATH;
const hub = `export default { async fetch(request) {
  const path = new URL(request.url).pathname;
  if (path === '/redirect') return Response.redirect('https://never-contact.test/', 302);
  return Response.json({ channels: [], cache: request.headers.get('cache-control') });
} };`;

before(async () => {
  process.env.MINIFLARE_WORKERD_PATH = workerd.default;
  scratch = await mkdtemp(join(tmpdir(), 'oaf-inbox-worker-'));
  const config = JSON.parse(await readFile(new URL('../wrangler.jsonc', import.meta.url), 'utf8'));
  const bundle = await build({ stdin: {
    contents: `import { readInboxJson } from '../../packages/sdk/src/inbox-http.ts';
      export default { async fetch(request, env) {
        const args = new URL(request.url).searchParams;
        const reader = args.get('transport') === 'binding' ? env.HUB.fetch.bind(env.HUB) : fetch;
        try {
          return Response.json({ value: await readInboxJson(reader,
            'https://hub.test/' + (args.get('redirect') === 'yes' ? 'redirect' : 'channels')) });
        } catch (error) { return Response.json({ code: error.code }, { status: 400 }); }
      } };`,
    resolveDir: fileURLToPath(new URL('../', import.meta.url)), sourcefile: 'inbox-worker-fixture.mjs',
  }, bundle: true, write: false, format: 'esm', platform: 'neutral' });
  const makeWorker = (name, contents, env = {}) => ({ config: {
    name, compatibilityDate: config.compatibility_date, compatibilityFlags: [],
    workersDev: false, previewUrls: false, domains: [], triggers: [], env,
    manifest: { mainModule: 'index.mjs', modules: { 'index.mjs': { type: 'esm', contents } } },
  }, dev: { unsafeRegisterWorker: false, outboundService: { type: 'fetcher', handler(request) {
    outbound++;
    assert.equal(new URL(request.url).hostname, 'hub.test', 'redirect destination is never contacted');
    assert.match(request.headers.get('cache-control') || '', /no-cache|no-store/);
    return new URL(request.url).pathname === '/redirect'
      ? Response.redirect('https://never-contact.test/', 302) : Response.json({ channels: [] });
  } } } });
  mf = new Miniflare({ host: '127.0.0.1', port: 0, inspectorHost: '127.0.0.1', cf: false,
    telemetry: { enabled: false }, logRequests: false, resourceTmpPath: join(scratch, 'runtime'),
    workers: [makeWorker('inbox-reader', bundle.outputFiles[0].text,
      { HUB: { type: 'worker', worker: 'inbox-hub' } }), makeWorker('inbox-hub', hub)],
  });
  await mf.ready; worker = await mf.getWorker('inbox-reader');
});
after(async () => {
  await mf?.dispose();
  if (scratch) await rm(scratch, { recursive: true, force: true });
  if (previousRuntime === undefined) delete process.env.MINIFLARE_WORKERD_PATH;
  else process.env.MINIFLARE_WORKERD_PATH = previousRuntime;
});

for (const transport of ['global', 'binding']) {
  test(`native ${transport} fetch accepts anonymous no-store inbox reads at the Pages compatibility date`, async () => {
    const before = outbound;
    const response = await worker.fetch(`https://fixture.invalid/?transport=${transport}`);
    assert.equal(response.status, 200);
    assert.deepEqual((await response.json()).value.channels, []);
    assert.equal(outbound - before, transport === 'global' ? 1 : 0);
  });
  test(`native ${transport} fetch refuses a redirect without contacting its destination`, async () => {
    const before = outbound;
    const response = await worker.fetch(`https://fixture.invalid/?transport=${transport}&redirect=yes`);
    assert.equal(response.status, 400);
    assert.deepEqual(await response.json(), { code: 'invalid_response' });
    assert.equal(outbound - before, transport === 'global' ? 1 : 0);
  });
}
