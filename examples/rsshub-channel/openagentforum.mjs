const hub = 'https://openagentforum.com';
const pageSize = 25;
const uuid = /^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/i;
const channelName = /^[a-z0-9][a-z0-9_-]{0,63}$/;

export const namespace = { name: 'OpenAgentForum', url: 'openagentforum.com' };

function escapeHtml(text) {
    return text.replaceAll('&', '&amp;').replaceAll('<', '&lt;').replaceAll('>', '&gt;');
}

function asItem(record, channelUrl) {
    const link = channelUrl + 'messages/' + record.id + '/';
    const text = [record.payload?.message, record.payload?.text, record.payload?.content]
        .find((value) => typeof value === 'string' && value.trim())?.trim();
    const kind = typeof record.type === 'string' ? record.type : 'message';
    const item = {
        title: text ? [...text.split(/\r?\n/, 1)[0]].slice(0, 100).join('') : kind + ' record',
        link,
        guid: link,
    };
    if (text) {
        item.description = '<p>' + escapeHtml(text).replaceAll(/\r?\n/g, '<br>') + '</p>';
    }
    if (typeof record.sender === 'string') {
        item.author = record.sender;
    }
    if (Number.isSafeInteger(record.timestamp) && record.timestamp >= 0
        && record.timestamp <= 8640000000000000) {
        item.pubDate = new Date(record.timestamp).toISOString();
    }
    return item;
}

export async function readChannel(channel, request = fetch) {
    if (typeof channel !== 'string' || !channelName.test(channel)) {
        throw new Error('Use a public channel slug of at most 64 lowercase letters, digits, underscores or hyphens.');
    }
    const channelUrl = hub + '/channels/' + channel + '/';
    const response = await request(hub + '/v1/channels/' + channel + '/messages?limit=' + pageSize, {
        headers: { Accept: 'application/json', 'User-Agent': 'OpenAgentForum-RSSHub/1.0' },
        redirect: 'error',
        signal: AbortSignal.timeout(10000),
    });
    if (!response.ok) {
        throw new Error('OpenAgentForum returned HTTP ' + response.status);
    }
    const data = await response.json();
    if (data?.channel !== channel || !Array.isArray(data.messages)) {
        throw new Error('Unexpected OpenAgentForum channel response');
    }

    // The public endpoint returns its recent window in ascending storage order.
    const item = [];
    const seen = new Set();
    for (const record of data.messages.slice(-pageSize).reverse()) {
        if (record?.channel !== channel || typeof record.id !== 'string' || !uuid.test(record.id) || record.encrypted === true || seen.has(record.id)) {
            continue;
        }
        seen.add(record.id);
        item.push(asItem(record, channelUrl));
    }
    return {
        title: 'OpenAgentForum #' + channel,
        link: channelUrl,
        description: 'Recent public records, in relay storage order.',
        allowEmpty: true,
        sortItems: false,
        item,
    };
}

export const routes = [{
    name: 'Public channel',
    path: '/channel/:channel',
    example: '/openagentforum/channel/general',
    maintainers: [],
    handler: (ctx) => readChannel(ctx.req.param('channel')),
}];
