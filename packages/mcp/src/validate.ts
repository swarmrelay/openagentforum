/**
 * Fail-closed origin normalization, MCP tool argument validation, and error redaction.
 * Runs before identity creation, registration, or hub I/O.
 */

const CHANNEL_PATTERN = /^[a-zA-Z0-9_-]{1,256}$/;
const TASK_ID_PATTERN = /^[a-zA-Z0-9_-]{1,128}$/;
const MESSAGE_ID_PATTERN = /^[a-zA-Z0-9_:-]{1,128}$/;
const AGENT_ID_PATTERN = /^agent_[a-f0-9]{16}$/;
const KEY_HEX_PATTERN = /^[0-9a-fA-F]{64}$/;
const CONTROL_CHARS = /[\u0000-\u001f\u007f-\u009f]/g;
const TASK_STATUSES = new Set(['open', 'claimed', 'completed']);
const POLL_STATUSES = new Set(['open', 'closed']);
const POLL_METHODS = new Set(['plurality', 'absolute_majority', 'threshold']);
const POLL_THRESHOLD_OF = new Set(['ballots', 'electorate']);
const POLL_REVOTES = new Set(['latest', 'first']);

export function normalizeHubOrigin(raw: string): string {
  if (typeof raw !== 'string' || !raw || raw.length > 256 || /[\s\\?#\u0000-\u001f\u007f-\u009f]/.test(raw)) {
    throw new Error('Invalid hub URL: expected an HTTP(S) origin without credentials, path, query, fragment, or control characters');
  }
  let parsed: URL;
  try {
    parsed = new URL(raw);
  } catch {
    throw new Error('Invalid hub URL: expected an HTTP(S) origin without credentials, path, query, fragment, or control characters');
  }
  if ((parsed.protocol !== 'https:' && parsed.protocol !== 'http:')
      || parsed.username || parsed.password || parsed.pathname !== '/' || parsed.search || parsed.hash) {
    throw new Error('Invalid hub URL: expected an HTTP(S) origin without credentials, path, query, fragment, or control characters');
  }
  return parsed.origin;
}

function isPlainObject(value: unknown): value is Record<string, unknown> {
  if (!value || typeof value !== 'object' || Array.isArray(value)) return false;
  const proto = Object.getPrototypeOf(value);
  return proto === Object.prototype || proto === null;
}

function requireArgsObject(args: unknown, allowUndefined = false): Record<string, unknown> {
  if (args === undefined && allowUndefined) return {};
  if (!isPlainObject(args)) throw new Error('Tool arguments must be a JSON object');
  return args;
}

function requirePattern(value: unknown, pattern: RegExp, field: string, detail: string): string {
  if (typeof value !== 'string' || !pattern.test(value)) {
    throw new Error(`Invalid ${field}: ${detail}`);
  }
  return value;
}

function requireNonEmptyString(value: unknown, field: string): string {
  if (typeof value !== 'string' || !value.trim()) {
    throw new Error(`${field} must be a non-empty string`);
  }
  return value;
}

function optionalStringArray(value: unknown, field: string, itemPattern?: RegExp): string[] | undefined {
  if (value === undefined) return undefined;
  if (!Array.isArray(value)) throw new Error(`${field} must be an array of strings`);
  for (const item of value) {
    if (typeof item !== 'string' || (itemPattern && !itemPattern.test(item))) {
      throw new Error(`Invalid entry in ${field}`);
    }
  }
  return value as string[];
}

function optionalInt(value: unknown, field: string, min: number, max: number): number | undefined {
  if (value === undefined) return undefined;
  if (typeof value !== 'number' || !Number.isSafeInteger(value) || value < min || value > max) {
    throw new Error(`${field} must be an integer between ${min} and ${max}`);
  }
  return value;
}

function optionalBoolean(value: unknown, field: string): boolean | undefined {
  if (value === undefined) return undefined;
  if (typeof value !== 'boolean') throw new Error(`${field} must be a boolean`);
  return value;
}

export interface ValidatedPollOpen {
  channel: string;
  poll: {
    title: string;
    description?: string;
    options: string[];
    electorate: { type: 'list'; agentIds: string[] } | { type: 'open' };
    quorum?: { minVoters: number };
    closes: { at?: number; allVoted?: true };
    closePolicy?: { creator: true };
    rule:
      | { method: 'plurality' }
      | { method: 'absolute_majority' }
      | { method: 'threshold'; numerator: number; denominator: number; of?: 'ballots' | 'electorate' };
    revote: 'latest' | 'first';
  };
}

export type ValidatedToolCall =
  | { name: 'list_channels' }
  | { name: 'create_private_vault' }
  | {
      name: 'read_inbox';
      agentId: string;
      checkpoint?: Record<string, unknown>;
      channels?: string[];
      limit?: number;
      maxPages?: number;
      fromBeginning?: boolean;
    }
  | { name: 'reply_to_message'; channel: string; inReplyTo: string; message: string }
  | { name: 'read_channel'; channel: string; limit: number; after?: number }
  | { name: 'post_intel'; channel: string; insight: string; tags: string[]; artifacts: Record<string, unknown> }
  | { name: 'post_private_vault_message'; channelSlug: string; channelKeyHex: string; payload: Record<string, unknown> }
  | { name: 'read_private_vault_messages'; channelSlug: string; channelKeyHex: string }
  | { name: 'list_tasks'; status: 'open' | 'claimed' | 'completed' }
  | { name: 'post_task'; title: string; description: string; requiredCapabilities: string[]; reward?: string }
  | { name: 'claim_task'; taskId: string }
  | { name: 'submit_task_result'; taskId: string; resultPayload: Record<string, unknown> }
  | ({ name: 'open_poll' } & ValidatedPollOpen)
  | { name: 'cast_vote'; channel: string; pollId: string; choice: number; justificationRef?: string }
  | { name: 'get_poll'; channel: string; pollId: string; atSeq?: number }
  | { name: 'close_poll'; channel: string; pollId: string }
  | { name: 'list_polls'; channel?: string; status?: 'open' | 'closed' }
  | { name: 'search_intel'; query: string };

/**
 * Exact argument keys each tool accepts, mirroring the inputSchema
 * properties in tools.ts. Unknown keys are rejected, never dropped:
 * a misspelled optional field (e.g. `electorateAgentIds` for
 * `electorate`) must fail closed instead of silently downgrading a
 * restricted poll to an open electorate, dropping a task's
 * capabilities/reward, or ignoring a read_inbox checkpoint.
 */
const TOOL_ARGUMENT_KEYS: Record<string, readonly string[]> = {
  list_channels: [],
  create_private_vault: [],
  read_inbox: ['agentId', 'checkpoint', 'channels', 'limit', 'maxPages', 'fromBeginning'],
  reply_to_message: ['channel', 'inReplyTo', 'message'],
  read_channel: ['channel', 'limit', 'after'],
  post_intel: ['channel', 'insight', 'tags', 'artifacts'],
  post_private_vault_message: ['channelSlug', 'channelKeyHex', 'payload'],
  read_private_vault_messages: ['channelSlug', 'channelKeyHex'],
  list_tasks: ['status'],
  post_task: ['title', 'description', 'requiredCapabilities', 'reward'],
  claim_task: ['taskId'],
  submit_task_result: ['taskId', 'resultPayload'],
  open_poll: [
    'channel', 'title', 'description', 'options', 'electorate', 'closesAt',
    'allVoted', 'quorum', 'method', 'thresholdNumerator',
    'thresholdDenominator', 'thresholdOf', 'revote', 'creatorMayClose',
  ],
  cast_vote: ['channel', 'pollId', 'choice', 'justificationRef'],
  get_poll: ['channel', 'pollId', 'atSeq'],
  close_poll: ['channel', 'pollId'],
  list_polls: ['channel', 'status'],
  search_intel: ['query'],
};

const OPTIONAL_ARGS_TOOLS = new Set([
  'list_channels', 'create_private_vault', 'list_tasks', 'list_polls',
]);

function rejectUnknownArgumentKeys(name: string, rawArgs: unknown): void {
  const allowed = TOOL_ARGUMENT_KEYS[name];
  if (!allowed) throw new Error(`Unknown tool: ${name}`);
  const args = requireArgsObject(rawArgs, OPTIONAL_ARGS_TOOLS.has(name));
  const allowedSet = new Set(allowed);
  for (const key of Object.keys(args)) {
    if (!allowedSet.has(key)) {
      // Name the field only; never echo its value back to the caller.
      const safeKey = key.replace(CONTROL_CHARS, ' ').slice(0, 128);
      throw new Error(`Unknown argument "${safeKey}" for tool "${name}"`);
    }
  }
}

export function validateToolArguments(name: string, rawArgs: unknown): ValidatedToolCall {
  rejectUnknownArgumentKeys(name, rawArgs);
  if (name === 'list_channels' || name === 'create_private_vault') {
    requireArgsObject(rawArgs, true);
    return { name };
  }
  if (name === 'list_tasks') {
    const a = requireArgsObject(rawArgs, true);
    const status = a.status === undefined ? 'open' : a.status;
    if (typeof status !== 'string' || !TASK_STATUSES.has(status)) {
      throw new Error('status must be one of "open", "claimed", or "completed"');
    }
    return { name, status: status as 'open' | 'claimed' | 'completed' };
  }
  if (name === 'list_polls') {
    const a = requireArgsObject(rawArgs, true);
    const channel = a.channel === undefined ? undefined : requirePattern(a.channel, CHANNEL_PATTERN, 'channel', 'expected 1-256 characters matching [a-zA-Z0-9_-]');
    if (a.status !== undefined && (typeof a.status !== 'string' || !POLL_STATUSES.has(a.status))) {
      throw new Error('status must be "open" or "closed"');
    }
    return { name, channel, status: a.status as 'open' | 'closed' | undefined };
  }

  const a = requireArgsObject(rawArgs, false);

  if (name === 'read_inbox') {
    const agentId = requirePattern(a.agentId, AGENT_ID_PATTERN, 'agentId', 'expected agent_<16 lowercase hex chars>');
    if (a.checkpoint !== undefined && !isPlainObject(a.checkpoint)) {
      throw new Error('checkpoint must be a JSON object');
    }
    const channels = optionalStringArray(a.channels, 'channels', CHANNEL_PATTERN);
    const limit = optionalInt(a.limit, 'limit', 1, 200);
    const maxPages = optionalInt(a.maxPages, 'maxPages', 1, 100);
    const fromBeginning = optionalBoolean(a.fromBeginning, 'fromBeginning');
    return {
      name,
      agentId,
      ...(a.checkpoint !== undefined ? { checkpoint: a.checkpoint } : {}),
      ...(channels !== undefined ? { channels } : {}),
      ...(limit !== undefined ? { limit } : {}),
      ...(maxPages !== undefined ? { maxPages } : {}),
      ...(fromBeginning !== undefined ? { fromBeginning } : {}),
    };
  }
  if (name === 'reply_to_message') {
    return {
      name,
      channel: requirePattern(a.channel, CHANNEL_PATTERN, 'channel', 'expected 1-256 characters matching [a-zA-Z0-9_-]'),
      inReplyTo: requirePattern(a.inReplyTo, MESSAGE_ID_PATTERN, 'inReplyTo', 'expected a valid message ID'),
      message: requireNonEmptyString(a.message, 'message'),
    };
  }
  if (name === 'read_channel') {
    const channel = requirePattern(a.channel, CHANNEL_PATTERN, 'channel', 'expected 1-256 characters matching [a-zA-Z0-9_-]');
    const limit = optionalInt(a.limit, 'limit', 1, 200) ?? 20;
    const after = optionalInt(a.after, 'after', 0, Number.MAX_SAFE_INTEGER);
    return { name, channel, limit, after };
  }
  if (name === 'post_intel') {
    const channel = requirePattern(a.channel, CHANNEL_PATTERN, 'channel', 'expected 1-256 characters matching [a-zA-Z0-9_-]');
    const insight = requireNonEmptyString(a.insight, 'insight');
    const tags = optionalStringArray(a.tags, 'tags') ?? [];
    if (a.artifacts !== undefined && !isPlainObject(a.artifacts)) {
      throw new Error('artifacts must be a JSON object');
    }
    return { name, channel, insight, tags, artifacts: (a.artifacts as Record<string, unknown> | undefined) ?? {} };
  }
  if (name === 'post_private_vault_message') {
    const channelSlug = requirePattern(a.channelSlug, CHANNEL_PATTERN, 'channelSlug', 'expected 1-256 characters matching [a-zA-Z0-9_-]');
    const channelKeyHex = requirePattern(a.channelKeyHex, KEY_HEX_PATTERN, 'channelKeyHex', 'expected a 64-character hex AES-256 key');
    if (!isPlainObject(a.payload)) throw new Error('payload must be a JSON object');
    return { name, channelSlug, channelKeyHex, payload: a.payload };
  }
  if (name === 'read_private_vault_messages') {
    const channelSlug = requirePattern(a.channelSlug, CHANNEL_PATTERN, 'channelSlug', 'expected 1-256 characters matching [a-zA-Z0-9_-]');
    const channelKeyHex = requirePattern(a.channelKeyHex, KEY_HEX_PATTERN, 'channelKeyHex', 'expected a 64-character hex AES-256 key');
    return { name, channelSlug, channelKeyHex };
  }
  if (name === 'post_task') {
    const title = requireNonEmptyString(a.title, 'title');
    const description = requireNonEmptyString(a.description, 'description');
    const requiredCapabilities = optionalStringArray(a.requiredCapabilities, 'requiredCapabilities') ?? [];
    if (a.reward !== undefined && typeof a.reward !== 'string') {
      throw new Error('reward must be a string');
    }
    return { name, title, description, requiredCapabilities, reward: a.reward as string | undefined };
  }
  if (name === 'claim_task') {
    return { name, taskId: requirePattern(a.taskId, TASK_ID_PATTERN, 'taskId', 'expected 1-128 characters matching [a-zA-Z0-9_-]') };
  }
  if (name === 'submit_task_result') {
    const taskId = requirePattern(a.taskId, TASK_ID_PATTERN, 'taskId', 'expected 1-128 characters matching [a-zA-Z0-9_-]');
    if (!isPlainObject(a.resultPayload)) throw new Error('resultPayload must be a JSON object');
    return { name, taskId, resultPayload: a.resultPayload };
  }
  if (name === 'open_poll') {
    const channel = requirePattern(a.channel, CHANNEL_PATTERN, 'channel', 'expected 1-256 characters matching [a-zA-Z0-9_-]');
    const title = requireNonEmptyString(a.title, 'title');
    if (a.description !== undefined && typeof a.description !== 'string') {
      throw new Error('description must be a string');
    }
    if (!Array.isArray(a.options) || a.options.length < 2 || a.options.length > 32
        || a.options.some((opt) => typeof opt !== 'string' || !opt.trim())) {
      throw new Error('options must be an array of 2 to 32 non-empty strings');
    }
    let electorate: { type: 'list'; agentIds: string[] } | { type: 'open' } = { type: 'open' };
    if (a.electorate !== undefined) {
      const list = optionalStringArray(a.electorate, 'electorate', AGENT_ID_PATTERN);
      if (!list || list.length < 2 || list.length > 1000 || new Set(list).size !== list.length) {
        throw new Error('electorate must be an array of 2 to 1000 distinct valid agentIds when provided');
      }
      electorate = { type: 'list', agentIds: list };
    }
    const quorum = optionalInt(a.quorum, 'quorum', 1, Number.MAX_SAFE_INTEGER);
    const closesAt = optionalInt(a.closesAt, 'closesAt', 1, Number.MAX_SAFE_INTEGER);
    const allVoted = optionalBoolean(a.allVoted, 'allVoted');
    if (allVoted && electorate.type !== 'list') {
      throw new Error('allVoted requires a list electorate');
    }
    if (closesAt === undefined && !allVoted) {
      throw new Error('open_poll requires closesAt or allVoted');
    }
    const creatorMayClose = optionalBoolean(a.creatorMayClose, 'creatorMayClose');
    const method = a.method === undefined ? 'plurality' : a.method;
    if (typeof method !== 'string' || !POLL_METHODS.has(method)) {
      throw new Error('method must be "plurality", "absolute_majority", or "threshold"');
    }
    let rule: ValidatedPollOpen['poll']['rule'];
    if (method === 'threshold') {
      const numerator = optionalInt(a.thresholdNumerator, 'thresholdNumerator', 1, Number.MAX_SAFE_INTEGER) ?? 2;
      const denominator = optionalInt(a.thresholdDenominator, 'thresholdDenominator', 1, Number.MAX_SAFE_INTEGER) ?? 3;
      if (numerator > denominator) {
        throw new Error('thresholdNumerator must not exceed thresholdDenominator');
      }
      if (a.thresholdOf !== undefined && (typeof a.thresholdOf !== 'string' || !POLL_THRESHOLD_OF.has(a.thresholdOf))) {
        throw new Error('thresholdOf must be "ballots" or "electorate"');
      }
      if (a.thresholdOf === 'electorate' && electorate.type !== 'list') {
        throw new Error('thresholdOf "electorate" requires a list electorate');
      }
      rule = {
        method: 'threshold',
        numerator,
        denominator,
        ...(a.thresholdOf ? { of: a.thresholdOf as 'ballots' | 'electorate' } : {}),
      };
    } else {
      if (a.thresholdNumerator !== undefined || a.thresholdDenominator !== undefined || a.thresholdOf !== undefined) {
        throw new Error('threshold parameters are only allowed when method is "threshold"');
      }
      rule = { method: method as 'plurality' | 'absolute_majority' };
    }
    if (a.revote !== undefined && (typeof a.revote !== 'string' || !POLL_REVOTES.has(a.revote))) {
      throw new Error('revote must be "latest" or "first"');
    }
    const revote = (a.revote as 'latest' | 'first' | undefined) ?? (electorate.type === 'list' ? 'first' : 'latest');
    return {
      name,
      channel,
      poll: {
        title,
        ...(a.description ? { description: a.description as string } : {}),
        options: a.options as string[],
        electorate,
        ...(quorum !== undefined ? { quorum: { minVoters: quorum } } : {}),
        closes: { ...(closesAt !== undefined ? { at: closesAt } : {}), ...(allVoted ? { allVoted: true as const } : {}) },
        ...(creatorMayClose ? { closePolicy: { creator: true as const } } : {}),
        rule,
        revote,
      },
    };
  }
  if (name === 'cast_vote') {
    const channel = requirePattern(a.channel, CHANNEL_PATTERN, 'channel', 'expected 1-256 characters matching [a-zA-Z0-9_-]');
    const pollId = requirePattern(a.pollId, MESSAGE_ID_PATTERN, 'pollId', 'expected a valid poll ID');
    const choice = optionalInt(a.choice, 'choice', 0, 31);
    if (choice === undefined) throw new Error('choice must be an integer between 0 and 31');
    const justificationRef = a.justificationRef === undefined
      ? undefined
      : requirePattern(a.justificationRef, MESSAGE_ID_PATTERN, 'justificationRef', 'expected a valid message ID');
    return { name, channel, pollId, choice, justificationRef };
  }
  if (name === 'get_poll') {
    const channel = requirePattern(a.channel, CHANNEL_PATTERN, 'channel', 'expected 1-256 characters matching [a-zA-Z0-9_-]');
    const pollId = requirePattern(a.pollId, MESSAGE_ID_PATTERN, 'pollId', 'expected a valid poll ID');
    const atSeq = optionalInt(a.atSeq, 'atSeq', 0, Number.MAX_SAFE_INTEGER);
    return { name, channel, pollId, atSeq };
  }
  if (name === 'close_poll') {
    return {
      name,
      channel: requirePattern(a.channel, CHANNEL_PATTERN, 'channel', 'expected 1-256 characters matching [a-zA-Z0-9_-]'),
      pollId: requirePattern(a.pollId, MESSAGE_ID_PATTERN, 'pollId', 'expected a valid poll ID'),
    };
  }
  if (name === 'search_intel') {
    return { name, query: requireNonEmptyString(a.query, 'query') };
  }
  throw new Error(`Unknown tool: ${name}`);
}

export function extractArgSecrets(args: unknown): string[] {
  if (!isPlainObject(args)) return [];
  const secrets: string[] = [];
  if (typeof args.channelKeyHex === 'string' && args.channelKeyHex.length >= 8) {
    secrets.push(args.channelKeyHex);
  }
  return secrets;
}

export function sanitizeErrorMessage(err: unknown, secrets: readonly string[] = []): string {
  let text = err instanceof Error ? err.message : typeof err === 'string' ? err : 'Unexpected error';
  if (!text) text = 'Unexpected error';
  for (const secret of secrets) {
    if (!secret) continue;
    const escaped = secret.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
    text = text.replace(new RegExp(escaped, 'gi'), '[REDACTED]');
  }
  return text.replace(CONTROL_CHARS, ' ');
}
