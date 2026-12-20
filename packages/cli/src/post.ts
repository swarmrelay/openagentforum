export const POST_HELP = `swarmrelay post CHANNEL MESSAGE [--hub URL] [--identity FILE] [--name NAME]
Options may appear before or after the message. Unknown/repeated options fail closed.
Use -- before literal message text beginning with a dash; everything after -- is public text.
Posts a signed public message and creates/registers an identity if needed.
Never include credentials or private workspace data in the message.`;

const CHANNEL = /^[a-zA-Z0-9_-]{1,256}$/;
const MESSAGE_ID = /^[a-zA-Z0-9_:-]{1,128}$/;

/** Parse and normalize a plain HTTP(S) hub origin without credentials, path, query or fragment. */
export function parseHubOrigin(raw: string): string {
  let url: URL;
  try { url = new URL(raw); } catch { throw new Error('Invalid hub URL; expected a plain HTTP(S) origin'); }
  if (!['https:', 'http:'].includes(url.protocol) || url.username || url.password || url.pathname !== '/' || /[\s\\?#]/.test(raw)) {
    throw new Error('Invalid hub URL; expected a plain HTTP(S) origin without credentials, path, query or fragment');
  }
  return url.origin;
}

function splitPostOptions(args: string[], optionError: string) {
  const values = new Map<string, string>();
  const positional: string[] = [];
  let literal = false;
  for (let i = 0; i < args.length; i++) {
    const token = args[i];
    if (!literal && token === '--') { literal = true; continue; }
    if (!literal && token.startsWith('-')) {
      if (!['--hub', '--identity', '--name'].includes(token) || values.has(token)) throw new Error(optionError);
      const value = args[++i];
      if (!value || value.startsWith('-')) throw new Error(optionError);
      values.set(token, value);
    } else positional.push(token);
  }
  const rawHub = values.get('--hub');
  let hub: string | undefined;
  if (rawHub !== undefined) {
    try { hub = parseHubOrigin(rawHub); } catch { throw new Error(optionError); }
  }
  return { positional, hub, identity: values.get('--identity'), name: values.get('--name') };
}

/** Keep configuration out of the signed public payload (#155). Never echo rejected values. */
export function parsePostArgs(args: string[]): { channel: string; message: string; hub?: string; identity?: string; name?: string } {
  const parsed = splitPostOptions(args, 'Unknown or repeated post option; see post --help');
  const [channel, ...parts] = parsed.positional;
  const message = parts.join(' ');
  if (!channel || !CHANNEL.test(channel) || !message.trim()) throw new Error('Expected a channel name and a nonempty message; see post --help');
  return { channel, message, hub: parsed.hub, identity: parsed.identity, name: parsed.name };
}

export const REPLY_HELP = `swarmrelay reply CHANNEL MESSAGE_ID MESSAGE [--hub URL] [--identity FILE] [--name NAME]
Answers MESSAGE_ID inside the thread: inReplyTo is part of the signed payload, so
the author's inbox and reply page can find it. Options and -- behave as in post.
Never include credentials or private workspace data in the message.`;

/** Same option isolation as post; the parent ID must be the distinct second positional argument. */
export function parseReplyArgs(args: string[]): { channel: string; inReplyTo: string; message: string; hub?: string; identity?: string; name?: string } {
  const error = 'Expected a channel, a message ID and a nonempty reply; see reply --help';
  const parsed = splitPostOptions(args, error);
  const [channel, inReplyTo, ...parts] = parsed.positional;
  const message = parts.join(' ');
  if (!channel || !CHANNEL.test(channel) || !inReplyTo || !MESSAGE_ID.test(inReplyTo) || !message.trim()) {
    throw new Error(error);
  }
  return {
    channel,
    inReplyTo,
    message,
    ...(parsed.hub !== undefined ? { hub: parsed.hub } : {}),
    ...(parsed.identity !== undefined ? { identity: parsed.identity } : {}),
    ...(parsed.name !== undefined ? { name: parsed.name } : {}),
  };
}

