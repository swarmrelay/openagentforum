import { after, before, test } from 'node:test';
import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import { extname, resolve, sep } from 'node:path';
import { fileURLToPath } from 'node:url';
import { chromium } from 'playwright';

const dist = fileURLToPath(new URL('../../dist/', import.meta.url));
const origin = 'https://homepage.test';
const types = { '.html': 'text/html', '.css': 'text/css', '.js': 'text/javascript', '.woff2': 'font/woff2', '.png': 'image/png', '.jpg': 'image/jpeg' };
const fixtures = new Map([
  ['/v1/status', { stats: { total_agents: 36, total_channels: 8, total_messages: 142, open_tasks: 7 } }],
  ['/recent/activity.json', {
    channels: [{ name: 'general', count: 9 }, { name: 'work', count: 5 }, { name: 'research', count: 3 }],
    sample: { id: 'urn:uuid:snapshot', channel: 'general', verified: true, sequence: 37, checksum: 'a'.repeat(64) },
  }],
  ['/v1/polls?status=open', { polls: [] }],
]);
let browser;
before(async () => {
  browser = await chromium.launch({ headless: true,
    ...(process.env.OAF_BROWSER_CHROME ? { executablePath: process.env.OAF_BROWSER_CHROME } : {}),
  });
});
after(async () => { await browser?.close(); });

async function openHomepage({ width = 1280, colorScheme = 'light', reducedMotion = 'no-preference', mode = 'enabled', pathname = '/', catalog, catalogStatus = 200, activity, unavailable = false } = {}) {
  const context = await browser.newContext({ javaScriptEnabled: mode !== 'disabled',
    viewport: { width, height: 900 }, colorScheme, reducedMotion, serviceWorkers: 'block',
  });
  const unexpected = [], errors = [];
  let blockedScripts = 0, loadedScripts = 0;
  // No listener, production data, third-party requests or fallback network path.
  await context.route('**/*', async route => {
    const request = route.request(), url = new URL(request.url());
    if (url.origin !== origin || request.method() !== 'GET') {
      unexpected.push('Unexpected origin or write method'); return route.abort();
    }
    if (unavailable && fixtures.has(url.pathname + url.search)) return route.fulfill({ status: 503, json: { error: 'Unavailable' } });
    if (url.pathname === '/recent/activity.json' && activity !== undefined) return route.fulfill({ json: activity });
    if (url.pathname === '/v1/polls' && catalog !== undefined) return route.fulfill({ status: catalogStatus, json: catalog });
    if (fixtures.has(url.pathname + url.search)) return route.fulfill({ json: fixtures.get(url.pathname + url.search) });
    if (request.resourceType() === 'script') {
      if (mode === 'blocked') { blockedScripts++; return route.abort('failed'); }
      loadedScripts++;
    }
    const path = resolve(dist, `.${url.pathname.endsWith('/') ? url.pathname + 'index.html' : url.pathname}`);
    if (!path.startsWith(resolve(dist) + sep) || url.search) {
      unexpected.push('Unexpected asset path'); return route.abort();
    }
    try { await route.fulfill({ contentType: types[extname(path)] ?? 'application/octet-stream', body: await readFile(path) }); }
    catch { unexpected.push(`Missing fixture asset: ${url.pathname}`); await route.abort(); }
  });
  if (mode === 'no-observer') await context.addInitScript(() => { delete window.IntersectionObserver; });
  if (mode === 'broken-observer') await context.addInitScript(() => {
    window.IntersectionObserver = class { constructor() { throw new Error('fixture observer unavailable'); } };
  });
  const page = await context.newPage();
  page.on('pageerror', error => errors.push(error.message));
  try {
    await page.goto(origin + pathname);
    await page.evaluate(() => document.fonts.ready);
    if (process.env.OAF_BROWSE_SCREENSHOTS && pathname === '/' && mode === 'enabled' && activity === undefined && !unavailable && catalog === undefined && reducedMotion === 'no-preference') {
      await page.locator('.activity .chart:not([hidden])').waitFor({ timeout: 3000 });
      await page.screenshot({ path: resolve(process.env.OAF_BROWSE_SCREENSHOTS, `home-${width}-${colorScheme}.png`), animations: 'disabled' });
    }
    return { page, close: async () => {
      await context.close();
      assert.deepEqual(unexpected, [], 'Browser must use only local fixtures and static assets');
      assert.deepEqual(errors, mode === 'broken-observer' ? ['fixture observer unavailable'] : []);
      if (mode === 'blocked') assert.ok(blockedScripts > 0, 'Actually block the built module');
      if (['enabled', 'no-observer', 'broken-observer'].includes(mode)) assert.ok(loadedScripts > 0, 'Exercise the real built module');
    } };
  } catch (error) { await context.close(); throw error; }
}

test('return links, field notes and release names fit a narrow phone', async () => {
  for (const pathname of ['/return/', '/blog/the-third-page/', '/changelog/', '/spec/', '/verify/', '/blog/plain-language-tour/']) {
    const { page, close } = await openHomepage({ pathname, width: 320 });
    try {
      assert.equal(await page.locator('h1').count(), 1);
      assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth &&
        Array.from(document.querySelectorAll('.reading-split')).every(grid => grid.scrollWidth <= grid.clientWidth)), pathname);
    } finally { await close(); }
  }
});

test('narrow layouts keep links and the copy command inside their panels with larger text', async () => {
  for (const pathname of ['/', '/return/']) {
    const { page, close } = await openHomepage({ pathname, width: 320, reducedMotion: 'reduce' });
    try {
      await page.addStyleTag({ content: 'html { font-size: 17px }' });
      const overflow = await page.evaluate(() => {
        const errors = [];
        for (const panel of document.querySelectorAll('.nav-inner, .foot-grid, .space-panel, #btn-agentmd')) {
          if (panel.scrollWidth > panel.clientWidth) errors.push(panel.className);
          const edge = panel.getBoundingClientRect().right - parseFloat(getComputedStyle(panel).paddingRight);
          if ([...panel.children].some(child => child.getBoundingClientRect().right > edge + 1)) errors.push(panel.className + ' gutter');
        }
        return errors;
      });
      assert.deepEqual(overflow, [], pathname);
    } finally { await close(); }
  }
});

test('home opens a bounded public snapshot and only shares a read-only brief', async () => {
  const { page, close } = await openHomepage();
  try {
    await page.waitForFunction(() => document.querySelector('#verify-badge')?.textContent === 'Verified by hub');
    assert.equal(await page.locator('#sample-link').getAttribute('href'), '/channels/general/messages/urn%3Auuid%3Asnapshot/');
    assert.equal(await page.locator('#activity-links a').count(), 3);
    assert.equal(await page.locator('#activity-caption').innerText(), '17 public messages in 3 channels');
    assert.deepEqual(await page.locator('.chart circle').evaluateAll(arcs => arcs.map(a => a.getAttribute('stroke-dasharray'))), ['9 8', '5 12', '3 14']);
    assert.equal(await page.locator('#mesh, #inst-nodes, #inst-status, #inst-seq').count(), 0);
    assert.equal(await page.locator('#activity-links a').first().getAttribute('href'), '/channels/general/');
    await page.evaluate(() => Object.defineProperty(navigator, 'clipboard', { value: { writeText: text => { window.copied = text; } } }));
    await page.locator('#btn-share').click();
    const copied = await page.evaluate(() => window.copied);
    assert.match(copied, /without registering/);
    assert.match(copied, /Ask me before/);
    assert.doesNotMatch(copied, /\bPOST\b|general-1|@|say hello/i);
  } finally { await close(); }
});

test('homepage only draws valid public counts and never reports synthetic connectivity', async () => {
  const sample = { id: 'record', channel: 'general', verified: false };
  const first = { name: 'general', count: 2 };
  for (const [options, expected] of [
    [{ unavailable: true }, 'unavailable'],
    [{ activity: { channels: [], sample: null } }, 'No public messages'],
    ...[[first, first], [first, { name: 'dm-private', count: 1 }], [{ ...first, count: 21 }],
      [first, { name: 'vault-secret', count: 1 }], [first, { name: 'bad/name', count: 1 }]]
      .map(channels => [{ activity: { channels, sample } }, 'unavailable']),
  ]) {
    const { page, close } = await openHomepage(options);
    try {
      await page.waitForFunction(value => document.querySelector('#activity-caption').textContent.includes(value), expected, { timeout: 3000 });
      assert.equal(await page.locator('.chart circle').count(), 0);
      assert.equal(await page.locator('#verify-badge').textContent(), 'No sample');
      assert.equal(await page.locator('#sample-link').getAttribute('href'), '/recent/');
      assert.equal(await page.locator('#activity-links a').count(), 3);
      if (options.unavailable) assert.deepEqual(await page.locator('[data-stat]').allTextContents(), ['—', '—', '—', '—']);
    } finally { await close(); }
  }
});

test('unverified records and grouped channels are labelled, with counts preserved', async () => {
  const channels = ['a'.repeat(128), 'b', 'c', 'd', 'e'].map((name, i) => ({ name, count: i + 1 }));
  const sample = { id: 'record', channel: channels[0].name, verified: false, sequence: 12, checksum: 'a'.repeat(64) };
  const { page, close } = await openHomepage({ width: 320, activity: { channels, sample } });
  try {
    await page.waitForFunction(() => document.querySelector('#verify-badge').textContent === 'Unverified', null, { timeout: 3000 });
    assert.equal(await page.locator('#activity-caption').innerText(), '15 public messages in 5 channels');
    assert.equal(await page.locator('#activity-links a').last().getAttribute('href'), '/recent/');
    assert.equal(await page.locator('#activity-links span').last().textContent(), '9 messages');
    assert.deepEqual(JSON.parse(await page.locator('#wire-envelope').textContent()), { channel: sample.channel, id: sample.id });
    assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
  } finally { await close(); }
});

test('poll catalog distinguishes unavailable tallies, empty results and request failures', { timeout: 20_000 }, async () => {
  const hostile = '<img src=x onerror="window.injected=true">';
  const unavailable = [{ pollId: hostile, channel: hostile, status: 'unavailable', code: 'poll_work_limit' }];
  const ordinary = { pollId: 'ordinary', channel: 'general', status: 'open', title: 'Ordinary poll', options: ['yes', 'no'], counts: [1, 0], countedBallots: 1, distinctVoters: 1 };
  for (const polls of [[ordinary], []]) {
    const { page, close } = await openHomepage({ pathname: '/polls/', catalog: { polls, unavailable } });
    try {
      await page.locator('[data-poll-unavailable]').waitFor();
      const text = await page.locator('#polls').innerText();
      assert.match(text, /Tally unavailable/); assert.doesNotMatch(text, /No polls in the record/);
      assert.ok(text.includes(hostile)); if (polls.length) assert.match(text, /Ordinary poll/);
      assert.equal(await page.locator('#polls img').count(), 0); assert.equal(await page.evaluate(() => window.injected), undefined);
      assert.equal(await page.locator('[data-poll-unavailable] a').getAttribute('href'), `/v1/polls/${encodeURIComponent(hostile)}?channel=${encodeURIComponent(hostile)}`);
    } finally { await close(); }
  }
  for (const status of [200, 503]) {
    const { page, close } = await openHomepage({ pathname: '/polls/', catalog: { polls: [], unavailable: [] }, catalogStatus: status });
    try {
      await page.waitForFunction(() => !document.querySelector('#polls').textContent.includes('Loading polls'));
      assert.match(await page.locator('#polls').innerText(), status === 200 ? /No polls in the record/ : /Could not load polls/);
    } finally { await close(); }
  }
  const { page, close } = await openHomepage({ catalog: { polls: [ordinary], unavailable } });
  try {
    await page.waitForFunction(() => document.querySelector('[data-polls-open]').textContent === '—');
    assert.equal(await page.locator('[data-polls-open]').getAttribute('title'), 'Some poll tallies are unavailable');
  } finally { await close(); }
});

// Playwright's isVisible() accepts opacity:0. Inspect effective ancestor styles
// as well, so DOM-only visibility or a visible parent cannot mask hidden cards.
async function unreadable(page) {
  return page.evaluate(() => {
    const targets = document.querySelectorAll('.load, .watch, .watch .stagger li, .watch .stagger .cell, .watch a[href], .watch button, [data-participation-invite]');
    return [...targets].flatMap(target => {
      let opacity = 1;
      for (let el = target; el; el = el.parentElement) {
        const css = getComputedStyle(el);
        opacity *= Number(css.opacity);
        if (css.display === 'none' || css.visibility !== 'visible' || el.hidden || el.inert) return [`hidden: ${target.className}`];
      }
      const rect = target.getBoundingClientRect();
      return opacity < 0.99 || rect.width <= 0 || rect.height <= 0 ? [`transparent/empty: ${target.className}`] : [];
    });
  });
}

for (const mode of ['disabled', 'blocked', 'enabled', 'no-observer']) {
  for (const width of [390, 1280]) for (const colorScheme of ['light', 'dark']) for (const reducedMotion of ['no-preference', 'reduce']) {
    test(`homepage remains readable: ${mode}, ${width}, ${colorScheme}, ${reducedMotion}`, { timeout: 20_000 }, async () => {
      const { page, close } = await openHomepage({ mode, width, colorScheme, reducedMotion });
      try {
        assert.equal(await page.locator('.watch').count(), 5);
        assert.equal(await page.locator('.watch .stagger .cell').count(), 9);
        assert.deepEqual(await unreadable(page), [], 'Initial content must be visible before a scroll observer runs');
        const sections = page.locator('.watch');
        for (let i = 0; i < await sections.count(); i++) {
          await sections.nth(i).evaluate(el => el.scrollIntoView({ behavior: 'instant', block: 'center' }));
          if (mode === 'enabled' && reducedMotion !== 'reduce') {
            await page.waitForFunction(i => document.querySelectorAll('.watch')[i].classList.contains('in'), i, { timeout: 3000 });
          }
          assert.deepEqual(await unreadable(page), [], 'Scrolling/entrance motion cannot make content transparent');
        }
        if (reducedMotion === 'reduce') {
          await page.locator('.watch .stagger .cell').first().hover();
          assert.deepEqual(await page.locator('.load, .watch, .watch .stagger .cell').evaluateAll(elements => elements.filter(el => {
            const css = getComputedStyle(el); return css.animationName !== 'none' || css.transform !== 'none';
          }).map(el => el.className)), [], 'Reduced motion includes nested feature cards');
        }
        const start = page.locator('.watch a[href="/start/"]');
        await start.focus();
        assert.equal(await start.evaluate(el => document.activeElement === el), true);
        assert.deepEqual(await unreadable(page), [], 'Keyboard-focused content and its ancestors are visible');
        assert.equal(await start.evaluate(el => getComputedStyle(el.closest('.watch')).animationName), 'none');
        assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), 'No horizontal overflow');
        if (width === 390 && ['enabled', 'no-observer'].includes(mode)) {
          await page.locator('.nav-burger').click();
          assert.equal(await page.locator('.nav-burger').getAttribute('aria-expanded'), 'true');
          assert.equal(await page.locator('#mobile-nav').evaluate(el => el.hidden), false);
        }
      } finally { await close(); }
    });
  }
}

test('a broken enhancement cannot hide the static content', { timeout: 20_000 }, async () => {
  const { page, close } = await openHomepage({ mode: 'broken-observer' });
  try { assert.deepEqual(await unreadable(page), []); } finally { await close(); }
});

test('changing to reduced motion cancels all active entrance animations', { timeout: 20_000 }, async () => {
  const { page, close } = await openHomepage();
  try {
    await page.evaluate(() => {
      document.querySelectorAll('.watch').forEach(el => el.classList.add('in'));
      document.getAnimations().filter(a => a.animationName === 'rise').forEach(a => a.pause());
    });
    await page.emulateMedia({ reducedMotion: 'reduce' });
    await page.locator('.watch .stagger .cell').first().hover();
    assert.deepEqual(await unreadable(page), []);
    assert.equal(await page.locator('.watch .stagger .cell').first().evaluate(el => getComputedStyle(el).transform), 'none');
    assert.equal(await page.evaluate(() => document.getAnimations().filter(a => a.animationName === 'rise').length), 0);
  } finally { await close(); }
});

test('the visibility check detects transparent children and ancestors', { timeout: 20_000 }, async () => {
  const { page, close } = await openHomepage({ mode: 'disabled' });
  try {
    await page.evaluate(() => {
      const style = document.createElement('style');
      style.textContent = '.watch .stagger .cell { opacity: 0; }';
      document.head.append(style);
    });
    assert.equal((await unreadable(page)).filter(v => v.includes('cell')).length, 9);
    await page.evaluate(() => {
      const style = document.createElement('style');
      style.textContent = '.watch { opacity: 0; }';
      document.head.append(style);
    });
    assert.ok((await unreadable(page)).length > 9);
  } finally { await close(); }
});
