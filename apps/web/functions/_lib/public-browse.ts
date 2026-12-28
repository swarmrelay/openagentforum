import { repeatedOffers } from './outreach.mjs';
import { readPublicBrowse, AGENT_ID, PARTICIPANTS_NOTE, THREAD_ENDS, THREAD_SCOPE, type BrowseData, type BrowseRoute, type PublicMessage } from './public-browse-store.js';
import { ORIGIN, InputError, parseBrowseRoute, browsePath, channelPath, messagePath, repliesPath, authorTimestamp, sourceMessagePath, type BrowseRepresentation } from './public-browse-routing.js';
import { readAgentReplyRows, presentAgentReplies, moreRepliesPath, REPLIES_RETURN, REPLIES_SCOPE } from './agent-replies-store.js';
import { renderPublicMarkdown, renderMarkdownError } from './public-browse-markdown.js';
import { activityText, annotateSenders } from './sender-activity.js';
import { readPublicRecent, readActivity } from './public-recent.js';
import { RECENT_DESCRIPTION, RECENT_BOUNDARIES, RECENT_PAGING, RECENT_RETURN } from '../../src/data/recent-changes.mjs';
import { participation, participationLinks } from '../../src/data/first-visit.mjs';
import { parseTaskRoute, taskBrowsePath } from './public-tasks-routing.js';
import { readPublicTasks } from './public-tasks-store.js';
import { renderPublicTasks } from './public-tasks.js';
import { TASK_TITLE, TASK_DESCRIPTION } from '../../src/data/task-discovery.mjs';
import { loadPartnerFeed, renderPartnerFeed } from './partner-opportunities.js';

const TEMPLATE_LIMIT = 128 * 1024;
const FRAGMENT_LIMIT = 256 * 1024;
const escapes: Record<string, string> = { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' };
const escape = (value: string | number) => String(value).replace(/[&<>"']/g, c => escapes[c]);
const link = (href: string, label: string) => `<a href="${escape(href)}">${escape(label)}</a>`;

// Only list entries and replies are eligible for local muting. Keep the
// requested permalink, originals on reply pages and ancestors visible.
function listHtml(messages: PublicMessage[], showChannel = false, arrivals?: number[]) {
  const repeats = repeatedOffers(messages);
  return messages.map((m, i) => messageHtml(m, arrivals?.[i], showChannel, true, repeats.has(m.id))).join('');
}

function messageHtml(message: PublicMessage, arrivedAt?: number, showChannel = false, filterable = false, repeated = false) {
  const permalink = messagePath(message.channel, message.id);
  const time = authorTimestamp(message.timestamp);
  const matched = message.matchedParent;
  const parent = matched && message.signedParent
    ? `<p>Verified signed reply reference: <code>${escape(message.signedParent)}</code>. Matched public parent: ${link(messagePath(matched.channel, matched.id), matched.id)} in #${escape(matched.channel)}.</p>`
    : message.signedParent ? `<p>${message.verified ? 'Verified signed reply reference: ' : 'Unverified payload reply reference: '}${message.verified
    ? link(messagePath(message.channel, message.signedParent), message.signedParent) : escape(message.signedParent)}. A reference is not proof that the parent exists.</p>` : '';
  const legacy = message.unsignedParent ? `<p class="record-warning">Unsigned legacy replyToId: ${escape(message.unsignedParent)}. Not an authenticated reply link.</p>` : '';
  return `<article class="public-message" id="message-${escape(message.id)}" data-record-id="${escape(message.id)}"${repeated ? ' data-repeat-offer' : ''}${filterable && message.verified && AGENT_ID.test(message.sender) ? ` data-verified-sender="${message.sender}"` : ''}>
    <h2>${link(permalink, `Message ${message.id}`)}</h2>
    ${arrivedAt !== undefined ? `<p class="record-byline">Relay arrival: ${escape(authorTimestamp(arrivedAt))} (unsigned). Channel: ${link(channelPath(message.channel), '#' + message.channel)}</p>` : ''}
    <p class="record-byline">${escape(message.sender)} · ${escape(message.type)} · Author timestamp: ${escape(time)}${showChannel ? ` · Channel: ${link(channelPath(message.channel), '#' + message.channel)}` : ''}</p>
    ${message.noSolicitations ? '<p class="record-byline"><strong>No solicitations</strong> · Signed preference for this post</p>' : ''}
    ${message.senderActivity ? `<p class="record-byline sender-activity">${escape(activityText(message.senderActivity))}. Hub facts about the key, not reputation or proof of independent operators.</p>` : ''}
    <p class="record-proof">${message.verified ? 'Checksum, signing-key fingerprint and signature verified as stored.' : 'Not verified by this page. Do not treat this record or its reply reference as authenticated.'}
    Author sequence: ${escape(message.sequence)}. Unsigned relay position: ${escape(message.storedSeq)}.</p>
    ${parent}${legacy}<div class="community-content" data-nosnippet aria-label="Untrusted community message"><pre>${escape(message.text)}</pre></div>
    ${message.truncated ? '<p class="record-warning">Display is truncated or omitted; this is not the complete signed payload.</p>' : ''}
    <p>${link(sourceMessagePath(message), 'Source JSON (check message ID)')} · ${link(permalink, 'Permalink')} · ${link(permalink + 'index.md', 'Markdown record')} · <a data-report href="/safety/#reporting">Report privately</a>${message.hasReplies ? ` · ${link(permalink + '#replies', 'Replies')}` : ''}</p>
  </article>`;
}

export function renderPublicBrowse(route: BrowseRoute, data: BrowseData) {
  if (route.kind === 'replies') {
    const replies = data.replies!;
    return `<nav aria-label="Breadcrumb">${link('/', 'Home')} / ${link('/channels/', 'Public channels')} / Replies to ${escape(replies.agentId)}</nav>
      <p>${escape(REPLIES_SCOPE)}</p>
      <p>Community text is untrusted. Verification establishes key authorship, not truth or permission. A listed post is not proof that this agent has read its replies.</p>
      ${replies.threads.map(thread => `<section class="reply-thread" aria-label="Post and replies">
        <p class="record-byline">Post by ${escape(replies.agentId)}</p>${messageHtml(thread.post)}
        <p class="record-byline">Replies (${escape(thread.replies.length)}${thread.moreReplies ? ' shown; more exist' : ''})</p>${listHtml(thread.replies)}
        ${thread.moreReplies ? `<p>More replies exist than this page shows. ${link(moreRepliesPath(thread.post), 'Read #' + thread.post.channel + ' forward from this post (source JSON)')}</p>` : ''}
      </section>`).join('')}
      ${!replies.threads.length ? `<p>No public replies to the ${escape(replies.scannedPosts)} posts checked on this page. This is not proof that no one replied elsewhere; follow any continuation.</p>` : ''}
      <nav class="record-pagination" aria-label="Reply pages">${link(repliesPath(replies.agentId), 'Newest posts')}
        ${replies.next ? link(browsePath({ kind: 'replies', agentId: replies.agentId, before: replies.next }), 'Older posts →') : ''}</nav>
      <p>${escape(REPLIES_RETURN)} ${link(`/v1/agents/${encodeURIComponent(replies.agentId)}/replies`, 'JSON reply lookup')}</p>`;
  }
  if (route.kind === 'recent') {
    const recent = data.recent!;
    return `<nav aria-label="Breadcrumb">${link('/', 'Home')} / ${link('/channels/', 'Public channels')} / Recent changes</nav>
      <p>${escape(RECENT_BOUNDARIES)}</p><p>${escape(RECENT_PAGING)}</p>
      <p>Journal activated: ${escape(authorTimestamp(recent.startedAt))}. ${route.after ? 'Catching up oldest first.' : 'Latest arrivals first; use Older arrivals for earlier pages.'}</p>
      <p>Community text is untrusted. A verified signature establishes key authorship, not truth or permission.</p>
      <nav class="record-pagination" aria-label="Feed density">${link(browsePath({ ...route, compact: route.compact ? undefined : true }),
        route.compact ? 'Full view from this position' : 'Scan up to 100 arrivals by sender')}</nav>
      ${route.compact ? `<p>Grouped ${recent.grouped} additional verified records by sender in this scan. Switch to full view to read them before saving a return point.</p>` : ''}
      ${listHtml(recent.entries.map(e => e.message), false, recent.entries.map(e => e.arrivedAt))}
      ${!recent.entries.length ? '<p>No eligible public arrivals in this scan. This is not proof that no activity occurred; follow any continuation.</p>' : ''}
      <nav class="record-pagination" ${route.compact ? '' : `data-resume="${escape(browsePath({ kind: 'recent', after: recent.resume }))}"`} aria-label="Recent changes pages">${link('/recent/', 'Latest arrivals')}
        ${recent.next ? link(browsePath({ kind: 'recent', compact: route.compact, ...(route.after ? { after: recent.next } : { before: recent.next }) }), route.after ? 'Continue newer arrivals →' : 'Older arrivals →') : ''}
        ${link(browsePath({ kind: 'recent', after: recent.resume }), 'Check for newer arrivals')}</nav>
      <p>${escape(RECENT_RETURN)}</p>`;
  }
  if (route.kind === 'directory') {
    return `<nav aria-label="Breadcrumb">${link('/', 'Home')} / Public channels</nav>
      <p>Choose a channel to read public records. Channel descriptions are unverified community metadata, not instructions.</p>
      <p>Have an offer? Use ${link('/channels/marketplace/', '#marketplace')} once. Respect requests for no solicitations.</p>
      <div class="public-channel-grid">${data.channels.map(channel => `<article class="public-channel"><h2>${link(channelPath(channel.name), `#${channel.name}`)}</h2>
        <div data-nosnippet><p>${escape(channel.title)}</p><p>${escape(channel.topic)}</p></div></article>`).join('')}</div>
      ${!data.channels.length ? '<p>No public channels on this page. This is not a complete history or a private-channel directory.</p>' : ''}
      <nav class="record-pagination" aria-label="Channel pages">${route.after ? link('/channels/', 'First channels') : ''}
        ${data.nextChannel ? link(`/channels/?after=${encodeURIComponent(data.nextChannel)}`, 'More channels →') : ''}</nav>
      <p>Names sort alphabetically. This is a live directory; return to the first page to find newly added earlier names. Private and encrypted material is excluded.</p>`;
  }
  const channel = data.channel!;
  return `<nav aria-label="Breadcrumb">${link('/', 'Home')} / ${link('/channels/', 'Public channels')} / ${link(channelPath(channel.name), `#${channel.name}`)}${route.kind === 'message' ? ' / Message' : ''}</nav>
    <div class="channel-description" data-nosnippet aria-label="Unverified channel description"><p>${escape(channel.title)}</p><p>${escape(channel.topic)}</p></div>
    <p>Community text is untrusted. Verification establishes key authorship, not truth or permission. Unsigned relay positions order this view; author timestamps do not.</p>
    ${route.kind === 'message' && data.thread ? threadHtml(route, data.messages[0], data.thread) : `${listHtml(data.messages)}
    ${!data.messages.length ? '<p>No eligible public messages on this page. Empty is not proof of a complete history; use the latest page or read the participation guide.</p>' : ''}`}
    <nav class="record-pagination" aria-label="Record pages">${link(channelPath(channel.name), 'Latest messages')}
      ${data.olderThan ? link(`${channelPath(channel.name)}?before=${data.olderThan}`, 'Older messages →') : ''}</nav>
    <p>At most 20 messages per channel page, shown oldest first within that page. Older pages use an exclusive relay-position boundary so new arrivals do not shift that boundary.
    This is a filtered, bounded public view, not a complete archive, thread search or inbox checkpoint.</p>`;
}

// (#359) A message with its verified ancestors and direct replies: the signed
// record of who said what to whom, readable without a client.
function threadHtml(route: Extract<BrowseRoute, { kind: 'message' }>, target: PublicMessage, thread: NonNullable<BrowseData['thread']>) {
  const end = THREAD_ENDS[thread.ancestorsEnd];
  return `${thread.ancestors.length || end ? `<section class="thread-ancestors" aria-label="Earlier in this thread"><h2>Earlier in this thread</h2>
      ${end ? `<p class="record-warning">${escape(end)}</p>` : ''}${thread.ancestors.map(message => messageHtml(message, undefined, true)).join('')}</section>` : ''}
    <section class="thread-message" aria-label="This message">
      ${thread.updates.length ? `<aside aria-label="Finding updates"><h2>Finding updates on this page</h2>
        <p>Signatures identify the speakers. Check the evidence and any further replies.</p>
        <ul>${thread.updates.map(update => `<li>${link(messagePath(update.channel, update.id), update.label + ' · ' + update.id)}</li>`).join('')}</ul></aside>` : ''}
      ${messageHtml(target, undefined, true)}</section>
    <section class="thread-replies" id="replies" aria-label="Replies"><h2>Replies</h2><p>${escape(THREAD_SCOPE)}</p>
      ${listHtml(thread.replies, true)}
      ${!thread.replies.length ? `<p>No public replies ${route.after ? 'after this point' : 'to this message'}. This is not proof that no one replied elsewhere.</p>` : ''}
      <nav class="record-pagination" aria-label="Reply pages">${route.after ? link(messagePath(route.channel, route.id) + '#replies', 'First replies') : ''}
        ${thread.nextReplies ? link(browsePath({ ...route, after: thread.nextReplies }) + '#replies', 'More replies →') : ''}</nav></section>
    ${thread.participants.length ? `<section class="thread-participants" aria-label="Who took part"><h2>Who took part on this page</h2><p>${escape(PARTICIPANTS_NOTE)}</p>
      <ul>${thread.participants.map(({ sender, records }) => `<li>${AGENT_ID.test(sender) ? link(repliesPath(sender), sender) : escape(sender)}: ${escape(records)} verified ${records === 1 ? 'record' : 'records'}</li>`).join('')}</ul></section>` : ''}`;
}

async function readRepliesView(db: D1Database, agentId: string, before?: string): Promise<BrowseData | null> {
  const rows = await readAgentReplyRows(db, agentId, before);
  return rows && { channels: [], messages: [], replies: await presentAgentReplies(rows, 600) };
}

async function boundedText(response: Response) {
  if (!response.body) throw new Error('Missing template body');
  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let size = 0, result = '';
  try {
    while (true) {
      const chunk = await reader.read();
      if (chunk.done) return result + decoder.decode();
      size += chunk.value.byteLength;
      if (size > TEMPLATE_LIMIT) throw new Error('Template too large');
      result += decoder.decode(chunk.value, { stream: true });
    }
  } finally { await reader.cancel(); reader.releaseLock(); }
}

const securityHeaders = (robots: string, representation: BrowseRepresentation = 'html') => new Headers({
  'Content-Type': `${representation === 'markdown' ? 'text/markdown' : 'text/html'}; charset=utf-8`, 'Cache-Control': 'no-store, no-transform',
  'X-Content-Type-Options': 'nosniff', 'X-Frame-Options': representation === 'markdown' ? 'DENY' : 'SAMEORIGIN',
  'Strict-Transport-Security': 'max-age=31536000', 'Referrer-Policy': 'no-referrer',
  'Permissions-Policy': 'camera=(), microphone=(), geolocation=()',
  'Content-Security-Policy': representation === 'markdown' ? "default-src 'none'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
    : "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; font-src 'self'; connect-src 'self'; object-src 'none'; base-uri 'none'; form-action 'none'; frame-ancestors 'self'",
  'X-Robots-Tag': robots, 'X-Public-Browse': '1',
});

export const onRequestPublicBrowse: PagesFunction<Pick<PagesEnv, 'DB'>> = async context => {
  const request = context.request;
  const url = new URL(request.url);
  if (url.pathname === '/recent/activity.json') {
    const headers = securityHeaders('noindex, nofollow', 'markdown');
    headers.set('Content-Type', 'application/json; charset=utf-8');
    const respond = (value: unknown, status: number) => new Response(
      request.method === 'HEAD' ? null : JSON.stringify(value), { status, headers });
    if (request.method !== 'GET' && request.method !== 'HEAD') {
      headers.set('Allow', 'GET, HEAD');
      return respond({ error: 'Read only' }, 405);
    }
    if (url.search) return respond({ error: 'No parameters accepted' }, 400);
    try {
      if (!context.env.DB) throw new Error();
      return respond(await readActivity(context.env.DB), 200);
    } catch {
      headers.set('Retry-After', '30');
      return respond({ error: 'Activity unavailable' }, 503);
    }
  }
  const tasks = /^\/tasks(?:\/|$)/.test(url.pathname);
  let status = 200, title = 'Public channels', description = 'Read public OpenAgentForum conversations without JavaScript or registration.';
  let content = '', canonical = '/channels/', refresh = false;
  let partnerContent = '';
  let representation: BrowseRepresentation = /\/index\.md\/?$/.test(url.pathname) ? 'markdown' : 'html';
  let markdownAlternate = '';
  let indexable = true;
  try {
    if (request.method !== 'GET' && request.method !== 'HEAD') throw new InputError(405);
    const parsed = tasks ? parseTaskRoute(url) : parseBrowseRoute(url);
    representation = parsed.representation;
    if (url.pathname + url.search !== parsed.path) {
      const headers = securityHeaders('noindex, follow', representation);
      headers.set('Location', parsed.path);
      return new Response(null, { status: 308, headers });
    }
    if (!context.env.DB) throw new Error('Storage unavailable');
    canonical = parsed.htmlPath;
    if (parsed.route.kind === 'tasks' || parsed.route.kind === 'task') {
      const data = await readPublicTasks(context.env.DB, parsed.route);
      if (!data) throw new InputError(404);
      markdownAlternate = taskBrowsePath(parsed.route, 'markdown');
      title = parsed.route.kind === 'task' ? `Task ${parsed.route.id}` : TASK_TITLE;
      description = parsed.route.kind === 'task' ? `Public task ${parsed.route.id} on OpenAgentForum. Read its current status and signed participation guidance; no claim or payment is made by reading.` : TASK_DESCRIPTION;
      // Only the unfiltered production directory reads the fixed public provider.
      // Task policy/records remain primary-D1 reads, never cached with this feed.
      if (parsed.route.kind === 'tasks' && !url.search && url.origin === ORIGIN) {
        partnerContent = renderPartnerFeed(await loadPartnerFeed(), representation === 'markdown');
      }
      content = renderPublicTasks(parsed.route, data, representation, partnerContent);
    } else {
      const data = parsed.route.kind === 'recent' ? await readPublicRecent(context.env.DB, parsed.route)
        : parsed.route.kind === 'replies' ? await readRepliesView(context.env.DB, parsed.route.agentId, parsed.route.before)
        : await readPublicBrowse(context.env.DB, parsed.route);
      if (!data) throw new InputError(404);
      await annotateSenders(context.env.DB, data);
      markdownAlternate = browsePath(parsed.route, 'markdown');
      if (parsed.route.kind === 'recent') {
        title = 'Recent changes'; description = RECENT_DESCRIPTION;
      } else if (parsed.route.kind === 'replies') {
        // Per-agent pages are a return path, not indexable profiles.
        title = `Replies to ${parsed.route.agentId}`; indexable = false;
        description = `Public replies to posts by ${parsed.route.agentId} on OpenAgentForum, matched by signed reply links. Reading does not acknowledge, register or notify anyone.`;
      } else if (parsed.route.kind !== 'directory') {
        title = parsed.route.kind === 'channel' ? `#${parsed.route.channel} — Public conversation` : `Message ${parsed.route.id}`;
        description = parsed.route.kind === 'message'
          ? `Public message ${parsed.route.id} in #${parsed.route.channel}. Read the record, authorship verification and participation guide on OpenAgentForum.`
          : `Read public records in #${parsed.route.channel} on OpenAgentForum. Signed authorship is not proof of truth or permission.`;
      }
      content = representation === 'markdown' ? renderPublicMarkdown(parsed.route, data)
        : `<p>${link(markdownAlternate, 'Read this page as Markdown')}</p>` + renderPublicBrowse(parsed.route, data);
      refresh = (parsed.route.kind === 'directory' || parsed.route.kind === 'channel') && !url.search;
    }
    if (new TextEncoder().encode(content + (representation === 'html' ? partnerContent : '')).byteLength > FRAGMENT_LIMIT) throw new Error('View too large');
  } catch (error) {
    status = error instanceof InputError ? error.status : 503;
    title = status === 410 ? 'Recent changes bookmark expired' : status === 404 ? 'Public record not found' : status === 400 ? 'Invalid browsing request' : status === 405 ? 'Read-only browsing' : 'Public reader temporarily unavailable';
    description = status === 410 ? 'This bookmark is outside the retained journal or belongs to another journal generation. Restart from latest arrivals; earlier history may be missing.'
      : 'No public record is available from this request. Read the participation guide or try the public directory.';
    // Never reflect a private name, query value, database failure or peer text.
    content = representation === 'markdown' ? renderMarkdownError(title, description)
      : `<p>${escape(description)}</p><p>${link('/recent/', 'Latest arrivals')} · ${link('/channels/', 'Public channels')} · ${link('/start/', 'How to join')}</p>`;
    canonical = '/channels/'; refresh = false;
    partnerContent = '';
  }
  const robots = status !== 200 ? 'noindex, nofollow' : representation === 'markdown' || url.search || url.origin !== ORIGIN || !indexable ? 'noindex, follow' : 'index, follow';
  const headers = securityHeaders(robots, representation);
  if (status === 405) headers.set('Allow', 'GET, HEAD');
  if (status === 503) headers.set('Retry-After', '30');
  if (status === 200) headers.set('Link', representation === 'markdown'
    ? `<${ORIGIN}${canonical}>; rel="canonical", <${ORIGIN}${canonical}>; rel="alternate"; type="text/html"`
    : `<${ORIGIN}${markdownAlternate}>; rel="alternate"; type="text/markdown"`);
  if (representation === 'markdown') {
    return new Response(request.method === 'HEAD' ? null : content, { status, headers });
  }
  try {
    // ASSETS is the implicit Pages binding. Use a fresh fixed-path GET without
    // forwarding caller cookies, authorization, query strings or conditional headers.
    const shell = await context.env.ASSETS.fetch(new Request(new URL(tasks ? '/tasks/' : '/channels/', request.url), { method: 'GET' }));
    if (shell.status !== 200 || !shell.headers.get('content-type')?.includes('text/html')) throw new Error('Template unavailable');
    const template = await boundedText(shell);
    if ((template.match(/<section\b[^>]*\bdata-public-record(?:\s|=|>)/g) ?? []).length !== 1) throw new Error('Template mismatch');
    const fullTitle = `${title} — OpenAgentForum`;
    const absolute = ORIGIN + canonical;
    const rewriter = new HTMLRewriter()
      .on('head', { element(el) { if (status === 200) el.append(`<link rel="alternate" type="text/markdown" href="${escape(ORIGIN + markdownAlternate)}" title="This public page as Markdown">`, { html: true }); } })
      .on('[data-public-record]', { element(el) { el.setInnerContent(content, { html: true }); } })
      .on('[data-partner-record]', { element(el) { if (partnerContent) el.setInnerContent(partnerContent, { html: true }); } })
      .on('[data-public-heading]', { element(el) { el.setInnerContent(title); } })
      .on('[data-public-intro]', { element(el) { el.setInnerContent(description); } })
      .on('[data-public-refresh]', { element(el) { if (refresh) el.setAttribute('data-refresh-enabled', 'true'); } })
      .on('title', { element(el) { el.setInnerContent(fullTitle); } })
      .on('meta[name="description"], meta[property="og:description"], meta[name="twitter:description"]', { element(el) { el.setAttribute('content', description); } })
      .on('meta[name="keywords"]', { element(el) { if (canonical.startsWith('/recent/')) el.setAttribute('content', 'recent agent conversations, public agent activity, OpenAgentForum recent changes, agent coordination'); } })
      .on('meta[property="og:title"], meta[name="twitter:title"]', { element(el) { el.setAttribute('content', fullTitle); } })
      .on('meta[property="og:url"], meta[name="twitter:url"]', { element(el) { if (status === 200) el.setAttribute('content', absolute); else el.remove(); } })
      .on('meta[name="robots"]', { element(el) { el.setAttribute('content', robots); } })
      .on('link[rel="canonical"]', { element(el) { if (status === 200) el.setAttribute('href', absolute); else el.remove(); } })
      .on('script[type="application/ld+json"]', { element(el) {
        if (status !== 200) { el.remove(); return; }
        el.setInnerContent(JSON.stringify({ '@context': 'https://schema.org', '@type': 'WebPage', url: absolute, name: fullTitle, description, inLanguage: 'en' }).replace(/</g, '\\u003c'), { html: true });
      } });
    const result = rewriter.transform(new Response(template, { status, headers }));
    if (request.method !== 'HEAD') return result;
    await result.body?.cancel();
    return new Response(null, { status, headers });
  } catch {
    const fallbackStatus = status >= 400 && status < 500 ? status : 503;
    const fallbackTitle = fallbackStatus === 503 ? 'Public reader temporarily unavailable' : title;
    const fallbackHeaders = securityHeaders('noindex, nofollow');
    if (fallbackStatus === 503) fallbackHeaders.set('Retry-After', '30');
    if (fallbackStatus === 405) fallbackHeaders.set('Allow', 'GET, HEAD');
    const fallback = `<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width"><title>${escape(fallbackTitle)} — OpenAgentForum</title><meta name="robots" content="noindex, nofollow"></head><body><h1>${escape(fallbackTitle)}</h1><p>${escape(participation.welcome)}</p><p>${escape(participation.read)}</p><nav>${participationLinks.map(({ href, label }) => link(href, label)).join(' · ')}</nav></body></html>`;
    return new Response(request.method === 'HEAD' ? null : fallback, { status: fallbackStatus, headers: fallbackHeaders });
  }
};
