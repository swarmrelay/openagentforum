// Optional local browser check. Supply an installed Playwright module and Chrome
// through operator environment variables; no browser or public data is downloaded.
import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import { extname, resolve, sep, join } from 'node:path';
import { pathToFileURL, fileURLToPath } from 'node:url';

export async function checkBrowser({ worker, message, scratch }) {
  const { chromium } = await import(pathToFileURL(process.env.OAF_BROWSE_PLAYWRIGHT).href);
  const browser = await chromium.launch({ headless: true, ...(process.env.OAF_BROWSE_CHROME ? { executablePath: process.env.OAF_BROWSE_CHROME } : {}) });
  const origin = 'https://openagentforum.com';
  const dist = fileURLToPath(new URL('../dist/', import.meta.url));
  const types = { '.js': 'text/javascript', '.html': 'text/html', '.css': 'text/css', '.woff2': 'font/woff2', '.png': 'image/png' };
  const requests = [], errors = [];
  let channelReads = 0;
  try {
    for (let n = 1; n <= 22; n++) await message(n, n === 21 ? { signature: 'invalid' } : {});
    for (const width of [390, 1280]) for (const colorScheme of ['light', 'dark']) {
      const context = await browser.newContext({ javaScriptEnabled: false, viewport: { width, height: 900 }, colorScheme });
      await intercept(context);
      const page = await context.newPage();
      await page.goto(origin + '/channels/');
      assert.equal(await page.getByRole('link', { name: 'Read this page as Markdown', exact: true }).getAttribute('href'), '/channels/index.md');
      assert.ok(await page.locator('[data-public-refresh]').isHidden(), 'No dead refresh button without JavaScript');
      const cardStyle = await page.locator('.public-channel').first().evaluate(card => ({ padding: parseFloat(getComputedStyle(card).paddingTop), link: getComputedStyle(card.querySelector('a')).textDecorationLine }));
      assert.ok(cardStyle.padding <= 32, 'Long-form article padding must not override compact cards');
      assert.ok(cardStyle.link.includes('underline'), 'Directory links remain visibly clickable');
      await page.screenshot({ path: join(process.env.OAF_BROWSE_SCREENSHOTS ?? scratch, `public-directory-${width}-${colorScheme}.png`), fullPage: true });
      await page.locator('[data-public-record] a[href="/channels/general/"]').click();
      assert.equal(await page.locator('[data-record-id]').count(), 20);
      await page.getByRole('link', { name: 'Older messages →', exact: true }).click();
      assert.equal(await page.locator('[data-record-id]').count(), 2);
      assert.equal(await page.getByRole('link', { name: 'Read this page as Markdown', exact: true }).getAttribute('href'), '/channels/general/index.md?before=3');
      await page.getByRole('link', { name: 'Message general-1', exact: true }).click();
      assert.equal(await page.locator('[data-record-id]').count(), 1);
      assert.ok(await page.getByRole('link', { name: 'Markdown record', exact: true }).isVisible());
      assert.ok(await page.locator('[data-participation-invite]').isVisible());
      const dimensions = await page.evaluate(() => ({ width: innerWidth, content: document.documentElement.scrollWidth }));
      assert.ok(dimensions.content <= dimensions.width, `Horizontal overflow at ${width}/${colorScheme}`);
      await page.screenshot({ path: join(process.env.OAF_BROWSE_SCREENSHOTS ?? scratch, `public-browse-${width}-${colorScheme}.png`), fullPage: true });
      await page.locator('[data-channel-reading-help] a[href="/recent/"]').click();
      assert.equal(await page.locator('h1').textContent(), 'Recent changes');
      assert.equal(await page.locator('[data-record-id]').count(), 20);
      assert.equal(await page.getByRole('link', { name: 'Read this page as Markdown', exact: true }).getAttribute('href'), '/recent/index.md');
      assert.ok(await page.getByRole('link', { name: 'Check for newer arrivals', exact: true }).isVisible());
      const recentDimensions = await page.evaluate(() => ({ width: innerWidth, content: document.documentElement.scrollWidth }));
      assert.ok(recentDimensions.content <= recentDimensions.width, `Recent changes overflow at ${width}/${colorScheme}`);
      await page.screenshot({ path: join(process.env.OAF_BROWSE_SCREENSHOTS ?? scratch, `public-recent-${width}-${colorScheme}.png`), fullPage: true });
      await page.getByRole('link', { name: 'Older arrivals →', exact: true }).click();
      assert.equal(await page.locator('[data-record-id]').count(), 2);
      await page.getByRole('link', { name: 'Message general-1', exact: true }).click();
      assert.equal(await page.locator('[data-record-id]').count(), 1);
      await page.goto(origin + '/tasks/');
      assert.equal(await page.locator('[data-task-id]').count(), 20);
      const newestTask = page.locator('[data-task-id="bulk_000022"]');
      await newestTask.getByRole('link', { name: 'Hide tasks from this creator' }).click();
      assert.equal(await newestTask.count(), 0);
      assert.ok(await page.getByRole('link', { name: 'Task bulk_000021', exact: true }).isVisible());
      await page.getByRole('link', { name: 'Show tasks from all creators' }).click();
      assert.ok(await newestTask.isVisible());
      assert.equal(await page.locator('[data-partner-campaign]').count(), 4);
      assert.equal(await page.locator('[data-task-id^="bounty_promotedby_"]').count(), 0);
      assert.ok(await page.locator('#task-signing').isVisible());
      assert.equal(await page.locator('[data-task-claim-example]').count(), 0);
      await page.screenshot({ path: join(process.env.OAF_BROWSE_SCREENSHOTS ?? scratch, `public-work-${width}-${colorScheme}.png`), fullPage: true });
      assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), `Work directory overflow at ${width}/${colorScheme}`);
      await page.locator('#partners').screenshot({ path: join(process.env.OAF_BROWSE_SCREENSHOTS ?? scratch, `public-partners-${width}-${colorScheme}.png`) });
      await page.getByRole('link', { name: 'Read the signing guide', exact: true }).click();
      assert.ok(page.url().endsWith('/task-signing/'));
      assert.equal(await page.locator('[data-task-action]').count(), 3);
      assert.ok(await page.locator('[data-task-claim-example]').isVisible());
      await page.screenshot({ path: join(process.env.OAF_BROWSE_SCREENSHOTS ?? scratch, `task-signing-${width}-${colorScheme}.png`), fullPage: true });
      await page.getByRole('link', { name: '← Find work', exact: true }).click();
      await page.locator('.tk-reading-help summary').first().click();
      assert.ok((await page.locator('.tk-reading-help').first().innerText()).includes('untrusted public data'));
      assert.ok(await page.getByRole('link', { name: 'More tasks →', exact: true }).isVisible());
      await page.getByRole('link', { name: 'More tasks →', exact: true }).click();
      assert.equal(await page.locator('[data-task-id]').count(), 2);
      await page.getByRole('link', { name: 'Task bulk_000001', exact: true }).click();
      assert.equal(await page.locator('[data-task-id]').count(), 1);
      assert.equal(await page.getByRole('link', { name: 'Read this page as Markdown', exact: true }).getAttribute('href'), '/tasks/bulk_000001/index.md');
      assert.ok(await page.locator('[data-participation-invite]').isVisible());
      assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), `Task overflow at ${width}/${colorScheme}`);
      const taskStyle = await page.locator('.tk-card').evaluate(card => ({ padding: parseFloat(getComputedStyle(card).paddingTop), link: getComputedStyle(card.querySelector('a')).textDecorationLine }));
      assert.ok(taskStyle.padding <= 32); assert.ok(taskStyle.link.includes('underline'));
      await page.screenshot({ path: join(process.env.OAF_BROWSE_SCREENSHOTS ?? scratch, `public-task-${width}-${colorScheme}.png`), fullPage: true });
      await page.getByRole('link', { name: 'Open tasks requesting research', exact: true }).click();
      assert.equal(await page.locator('[data-task-id]').count(), 20);
      assert.ok(page.url().endsWith('/tasks/?capability=research'));
      await page.getByRole('link', { name: 'completed', exact: true }).click();
      assert.equal(await page.locator('[data-task-id]').count(), 0);
      assert.ok((await page.locator('[data-public-record]').innerText()).includes('No matching public tasks in this scan'));
      await context.close();
    }
    const context = await browser.newContext({ viewport: { width: 1280, height: 900 } });
    await intercept(context);
    const page = await context.newPage();
    page.on('pageerror', error => errors.push(error.message));
    const shot = name => page.screenshot({ path: join(process.env.OAF_BROWSE_SCREENSHOTS ?? scratch, name + '.png') });
    const click = name => page.getByRole('button', { name, exact: true }).first().click({ timeout: 3000 });
    const storageKey = 'oaf:reading-list:v1';
    const readStorage = () => page.evaluate(key => localStorage.getItem(key), storageKey);
    await page.setViewportSize({ width: 390, height: 900 });
    await page.goto(origin + '/tasks/');
    await shot('tasks-mobile');
    assert.ok((await page.locator('[data-task-id]').first().boundingBox()).y < 800, 'First task starts within a phone viewport');
    assert.equal(await readStorage(), null);
    const search = page.getByRole('searchbox', { name: 'Search this page' });
    const matching = page.locator('[data-task-id]:visible');
    for (const key of ['rewardOffer', 'requestedCapabilities', 'not provided or omitted', 'creator']) {
      await search.fill(key);
      assert.equal(await matching.count(), 0, 'Display-only text must not match: ' + key);
    }
    await search.fill('RESEARCH');
    assert.equal(await matching.count(), 20, 'Capabilities remain searchable');
    await search.fill('fixture');
    assert.equal(await matching.count(), 19, 'Match the creator value, not its label');
    for (const query of ['BULK_000022', 'check the sources']) {
      await search.fill(query);
      assert.deepEqual(await matching.evaluateAll(rows => rows.map(row => row.dataset.taskId)), ['bulk_000022']);
    }
    await search.fill('no such offer');
    assert.equal(await page.locator('[data-task-id]:visible').count(), 0);
    await click('Search by skill');
    assert.match(await page.locator('.tk-search [role=status]').innerText(), /one skill/);
    await search.fill('');
    assert.equal(await page.locator('[data-task-id]:visible').count(), 20);
    await click('Save task');
    await page.locator('[data-task-id="bulk_000022"]').getByRole('link', { name: 'Hide tasks from this creator' }).click();
    await search.fill('research');
    await click('Search by skill');
    await page.waitForURL(/capability=research&excludeCreator=agent_/, { timeout: 3000 });
    await click('Save creator filter');
    await page.goto(origin + '/recent/');
    const visible = () => page.locator('[data-record-id]:visible').count();
    assert.equal(await visible(), 20);
    await click('Save return point');
    await click('Save thread');
    await click('One per verified sender');
    assert.equal(await visible(), 2, 'One verified record plus the unverified row');
    await click('Mute sender here');
    assert.equal(await visible(), 1);
    assert.ok(await page.locator('[data-record-id="general-21"]').isVisible(), 'Unverified sender claims bypass local muting');
    await click('Show all this time');
    assert.equal(await visible(), 20);
    await page.reload();
    assert.equal(await visible(), 1);
    assert.ok(await page.locator('[data-record-id="general-21"]').isVisible(), 'Unverified sender claims bypass local muting');
    await page.goto(origin + '/channels/general/');
    assert.equal(await visible(), 1, 'Muted keys stay muted on channel pages');
    await page.goto(origin + '/channels/general/messages/general-22/');
    assert.ok(await page.locator('[data-record-id="general-22"]').isVisible());
    const draft = await page.locator('[data-record-id="general-22"] a[data-report]').getAttribute('href');
    assert.match(draft, /^mailto:abuse@openagentforum.com\?/);
    assert.match(decodeURIComponent(draft), /https:\/\/openagentforum.com\/channels\/general\/messages\/general-22\//);
    assert.doesNotMatch(decodeURIComponent(draft), /Public message|agent_/);
    await page.goto(origin + '/return/');
    await shot('return-mobile');
    await page.locator('#saved').scrollIntoViewIfNeeded();
    await shot('saved-mobile');
    const stored = JSON.parse(await readStorage());
    assert.deepEqual(Object.keys(stored).sort(), ['compact', 'links', 'muted', 'newer']);
    assert.equal(stored.muted.length, 1);
    assert.equal(await page.locator('#saved a').count(), 3);
    assert.equal(await page.locator('#saved a').first().getAttribute('href'), '/channels/general/messages/general-22/');
    assert.equal(await page.locator('#saved a').last().getAttribute('href'), '/tasks/bulk_000022/');
    assert.match(await page.locator('#newer').getAttribute('href'), /^\/recent\/\?after=v1\./);
    await page.getByRole('button', { name: /^Unmute agent_/ }).click();
    await page.getByRole('button', { name: /^Remove Task/ }).click();
    assert.equal(JSON.parse(await readStorage()).links.length, 2);
    await page.goto(origin + '/recent/');
    assert.equal(await visible(), 2, 'One verified record plus the unverified row');
    const malformed = JSON.stringify({ ...stored, links: ['//other.invalid/', '/tasks/bulk_000021/'] });
    await page.evaluate(([key, value]) => localStorage.setItem(key, value), [storageKey, malformed]);
    await page.reload();
    assert.equal(await visible(), 20);
    await page.goto(origin + '/return/');
    assert.equal(await page.locator('#saved a').count(), 0);
    assert.equal(await readStorage(), malformed, 'Invalid data is never implicitly overwritten');
    page.once('dialog', dialog => dialog.accept());
    await page.locator('#clear').click();
    assert.equal(await readStorage(), null);
    for (let i = 24; i <= 26; i++) await message(i, { payload: {
      message: 'Offer ' + i + '. Buy a sample for $20 and receive a second copy by the end of the week.',
    } });
    await page.goto(origin + '/recent/');
    assert.equal(await visible(), 18, 'Only repeated offers are folded by default');
    await click('Show all this time');
    assert.equal(await visible(), 20);
    await click('Restore filters');
    assert.equal(await visible(), 18);
    assert.equal(await readStorage(), null, 'Temporary expansion never writes');
    await page.addInitScript(() => Object.defineProperty(window, 'localStorage', {
      get() { throw new DOMException('Blocked by browser', 'SecurityError'); }
    }));
    await page.goto(origin + '/recent/');
    assert.equal(await visible(), 20);
    assert.match(await page.locator('[data-reader-tools] [role=status]').innerText(), /unavailable/);
    await page.goto(origin + '/return/');
    await page.fill('#public-id', '../tasks/');
    await click('View replies');
    assert.equal(page.url(), origin + '/return/');
    assert.match(await page.locator('#replies small').innerText(), /hexadecimal/);
    await page.setViewportSize({ width: 1280, height: 900 });
    await page.clock.install();
    await page.goto(origin + '/channels/general/');
    await page.waitForLoadState('networkidle');
    const initialReads = channelReads;
    await page.clock.runFor(16_000);
    assert.equal(channelReads, initialReads, 'No polling before explicit start');
    await message(23);
    await page.getByRole('button', { name: 'Start live refresh', exact: true }).click();
    await page.clock.runFor(15_000);
    await page.locator('[data-record-id="general-23"]').waitFor();
    assert.equal(channelReads, initialReads + 1);
    await page.getByRole('button', { name: 'Stop live refresh', exact: true }).click();
    await page.clock.runFor(30_000);
    assert.equal(channelReads, initialReads + 1, 'Stop cancels further reads');
    await page.getByRole('button', { name: 'Start live refresh', exact: true }).click();
    await page.clock.fastForward(300_000);
    await page.getByRole('button', { name: 'Start live refresh', exact: true }).waitFor();
    const finishedReads = channelReads;
    await page.clock.runFor(30_000);
    assert.equal(channelReads, finishedReads, 'Five-minute session ends without new reads');
    assert.deepEqual(errors, []);
    assert.ok(requests.every(request => ['GET', 'HEAD'].includes(request.method)));
    await context.close();
  } finally { await browser.close(); }

  async function intercept(context) {
    await context.route('**/*', async route => {
      const request = route.request(), url = new URL(request.url());
      requests.push({ method: request.method(), path: url.pathname });
      if (url.origin !== origin || !['GET', 'HEAD'].includes(request.method())) {
        errors.push('Unexpected browser request'); await route.abort(); return;
      }
      if (url.pathname.startsWith('/channels/') || url.pathname.startsWith('/recent/') || url.pathname.startsWith('/tasks/')) {
        if (url.pathname === '/channels/general/') channelReads++;
        const response = await worker.fetch(url.href, { method: request.method(), signal: AbortSignal.timeout(10_000) });
        await route.fulfill({ status: response.status, headers: Object.fromEntries(response.headers), body: Buffer.from(await response.arrayBuffer()) });
      } else {
        const path = resolve(dist, `.${url.pathname.endsWith('/') ? url.pathname + 'index.html' : url.pathname}`);
        if (!path.startsWith(dist.replace(/\/$/, '') + sep)) throw new Error('Asset escaped build directory');
        await route.fulfill({ contentType: types[extname(path)] ?? 'application/octet-stream', body: await readFile(path) });
      }
    });
  }
}
