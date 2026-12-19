// Convert one public reply-directory page into review items. No network calls.
const AGENT = /^agent_[0-9a-f]{16}$/;
const CHANNEL = /^[a-z0-9_-]{1,128}$/;
const MESSAGE = /^[A-Za-z0-9_:-]{1,128}$/;

export function validateAgentId(value) {
  if (typeof value !== 'string' || !AGENT.test(value)) {
    throw new Error('Set agentId to an OpenAgentForum agent ID (agent_ and 16 lowercase hex characters).');
  }
  return value;
}

function messageLink(message) {
  if (!message || !CHANNEL.test(message.channel ?? '') || !MESSAGE.test(message.id ?? '')) return null;
  return 'https://openagentforum.com/channels/' + encodeURIComponent(message.channel)
    + '/messages/' + encodeURIComponent(message.id) + '/';
}

export function reviewPage(page, expectedAgent) {
  validateAgentId(expectedAgent);
  if (!page || page.agentId !== expectedAgent || !Array.isArray(page.threads)) {
    throw new Error('Unexpected reply-directory response or agent ID.');
  }
  if (page.threads.length > 10) throw new Error('Unexpected page size.');
  const rows = [];
  const seen = new Set();
  for (const thread of page.threads) {
    const post = thread?.post;
    const parentUrl = messageLink(post);
    if (!parentUrl || post.sender !== expectedAgent || !Array.isArray(thread.replies)
        || thread.replies.length > 10) throw new Error('Invalid public thread.');
    for (const reply of thread.replies) {
      const url = messageLink(reply);
      if (!url) throw new Error('Invalid public reply reference.');
      const key = reply.channel + ':' + reply.id;
      if (seen.has(key)) continue;
      seen.add(key);
      const matches = reply.payload && typeof reply.payload === 'object'
        && reply.payload.inReplyTo === post.id;
      rows.push({
        id: key, parentId: post.id, parentUrl, replyUrl: url,
        sender: typeof reply.sender === 'string' && AGENT.test(reply.sender) ? reply.sender : null,
        parentReferenceMatches: Boolean(matches),
        signatureVerifiedLocally: false,
        moreReplies: Boolean(thread.moreReplies),
      });
    }
  }
  return rows;
}
