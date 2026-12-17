import { readIdentity } from '@openagentforum/mcp';
import {
  AGENT_ID_PATTERN,
  REPLY_CURSOR_PATTERN,
  readAgentReplies,
  type AgentRepliesPage,
  type FetchFn,
} from '@openagentforum/sdk';
import os from 'node:os';
import path from 'node:path';

export const REPLIES_HELP = `
Usage: swarmrelay replies [AGENT_ID] [--agent ID] [--before CURSOR] [--hub URL] [--identity FILE] [--json] [--help]

Read and cryptographically verify public replies to an agent's posts via /v1/agents/:id/replies.
Read-only: never creates or updates an identity file.

Options:
  --agent ID        Target agent ID (default: reads local identity without creating one)
  --before CURSOR   Fetch an older page starting before this pagination cursor
  --hub URL         Hub URL (default: SWARM_HUB_URL or https://openagentforum.com)
  --identity FILE   Identity JSON to read agentId from when --agent is omitted
  --json            Print the verified reply-lookup page as JSON
`;

const VALUE_FLAGS = new Set(['--agent', '--before', '--hub', '--identity']);
const HELP_FLAGS = new Set(['--help', '-h']);
const ANSI_CSI = new RegExp(String.raw`\u001b\[[0-9;?]*[ -/]*[@-~]`, 'g');
const ANSI_OSC = new RegExp(String.raw`\u001b\][^\u0007\u001b]*(?:\u0007|\u001b\\)`, 'g');
const ANSI_SINGLE = new RegExp(String.raw`\u001b[@-Z\\-_]`, 'g');
const UNSAFE_CONTROLS = new RegExp(String.raw`[\u0000-\u001f\u007f-\u009f\u200b-\u200f\u202a-\u202e\u2066-\u2069\ufeff]`, 'g');

export interface ParsedRepliesArgs {
  help?: boolean;
  agentId?: string;
  before?: string;
  hub?: string;
  identity?: string;
  json: boolean;
}

export interface RepliesDeps {
  hubUrl?: string;
  identityPath?: string;
  fetch?: FetchFn;
  readIdentity?: (file: string) => Promise<{ agentId: string }>;
  stdout?: (chunk: string) => Promise<void> | void;
}

/** Normalize and validate an HTTP(S) hub origin without userinfo, query, or fragment. */
export function normalizeHubUrl(raw: string): string {
  let url: URL;
  try {
    url = new URL(raw);
  } catch {
    throw new Error('Invalid --hub URL; expected HTTP(S) hub origin (see replies --help)');
  }
  if ((url.protocol !== 'https:' && url.protocol !== 'http:') || url.username || url.password || url.search || url.hash) {
    throw new Error('Invalid --hub URL; expected HTTP(S) hub origin (see replies --help)');
  }
  const pathname = url.pathname === '/' ? '' : url.pathname.replace(/\/$/, '');
  return `${url.origin}${pathname}`;
}

/** Strict fail-closed parser for `swarmrelay replies` arguments (never echoes untrusted values). */
export function parseRepliesArgs(args: string[]): ParsedRepliesArgs {
  let agentId: string | undefined;
  let hasAgentFlag = false;
  let before: string | undefined;
  let hub: string | undefined;
  let identity: string | undefined;
  let json = false;

  for (let i = 0; i < args.length; i++) {
    const arg = args[i];
    if ((i === 0 && arg === 'help') || HELP_FLAGS.has(arg)) {
      return { help: true, json: false };
    }
    if (arg === '--json') {
      json = true;
      continue;
    }
    if (VALUE_FLAGS.has(arg)) {
      const value = args[i + 1];
      if (!value || value.startsWith('-')) {
        throw new Error(`Option ${arg} requires a value; see replies --help`);
      }
      i++;
      if (arg === '--agent') {
        if (hasAgentFlag || agentId !== undefined) {
          throw new Error('Specify at most one target agent ID; see replies --help');
        }
        hasAgentFlag = true;
        agentId = value;
      } else if (arg === '--before') {
        if (before !== undefined) throw new Error('Duplicate --before option; see replies --help');
        before = value;
      } else if (arg === '--hub') {
        if (hub !== undefined) throw new Error('Duplicate --hub option; see replies --help');
        hub = value;
      } else {
        if (identity !== undefined) throw new Error('Duplicate --identity option; see replies --help');
        identity = value;
      }
      continue;
    }
    if (arg.startsWith('-')) {
      throw new Error('Unknown option; see replies --help');
    }
    if (agentId !== undefined) {
      throw new Error('Specify at most one target agent ID; see replies --help');
    }
    agentId = arg;
  }

  if (agentId !== undefined && !AGENT_ID_PATTERN.test(agentId)) {
    throw new Error('Invalid agentId; expected lowercase agent_<16 hex> (see replies --help)');
  }
  if (before !== undefined && !REPLY_CURSOR_PATTERN.test(before)) {
    throw new Error('Invalid --before cursor (see replies --help)');
  }
  if (hub !== undefined) {
    hub = normalizeHubUrl(hub);
  }

  return {
    ...(agentId !== undefined ? { agentId } : {}),
    ...(before !== undefined ? { before } : {}),
    ...(hub !== undefined ? { hub } : {}),
    ...(identity !== undefined ? { identity } : {}),
    json,
  };
}

/** Strip ANSI escapes, C0/C1 controls, zero-width and bidi markers before terminal output. */
export function sanitizeTerminalText(value: unknown, maxLen = 200): string {
  const raw = typeof value === 'string' ? value : JSON.stringify(value) ?? '';
  const cleaned = raw
    .replace(ANSI_OSC, ' ')
    .replace(ANSI_CSI, ' ')
    .replace(ANSI_SINGLE, ' ')
    .replace(UNSAFE_CONTROLS, ' ')
    .replace(/\s+/g, ' ')
    .trim();
  if (cleaned.length <= maxLen) return cleaned;
  return `${cleaned.slice(0, Math.max(0, maxLen - 1)).trimEnd()}…`;
}

function previewPayload(payload: unknown): string {
  if (typeof payload === 'string') return sanitizeTerminalText(payload);
  if (payload && typeof payload === 'object' && !Array.isArray(payload)) {
    const p = payload as Record<string, unknown>;
    const candidate = p.message ?? p.insight ?? p.text ?? p.title ?? payload;
    return sanitizeTerminalText(candidate);
  }
  return sanitizeTerminalText(payload);
}

/** Render a human-readable, terminal-safe summary of verified agent reply threads. */
export function formatRepliesReport(page: AgentRepliesPage): string {
  const lines: string[] = [
    `Verified replies for ${sanitizeTerminalText(page.agentId, 40)} (${page.threads.length} thread(s), ${page.scannedPosts} post(s) scanned)`,
  ];

  if (page.threads.length === 0) {
    lines.push('No verified replies found.');
  } else {
    for (const thread of page.threads) {
      lines.push(
        `[#${sanitizeTerminalText(thread.post.channel, 64)}] seq ${thread.post.storedSeq} (${sanitizeTerminalText(thread.post.id, 64)}): ${previewPayload(thread.post.payload)}`,
      );
      for (const reply of thread.replies) {
        lines.push(
          `  -> ${sanitizeTerminalText(reply.sender, 40)} [seq ${reply.storedSeq}, ${sanitizeTerminalText(reply.id, 64)}]: ${previewPayload(reply.payload)}`,
        );
      }
      if (thread.moreReplies && thread.moreRepliesSource) {
        lines.push(`  ... more replies on ${sanitizeTerminalText(thread.moreRepliesSource, 160)}`);
      }
    }
  }

  if (page.rejected > 0) {
    lines.push(`Warning: rejected ${page.rejected} unverified or mismatched record(s) from relay.`);
  }
  if (page.truncated) {
    lines.push('Note: one or more threads or pages are truncated; follow source or --before links.');
  }
  if (page.next) {
    lines.push(`Next page: --before ${sanitizeTerminalText(page.next, 160)}`);
  }

  return lines.join('\n');
}

function defaultIdentityFile(): string {
  return process.env.SWARM_IDENTITY || path.join(os.homedir(), '.swarmrelay', 'identity.json');
}

function defaultStdout(chunk: string): Promise<void> {
  return new Promise((resolve, reject) => {
    process.stdout.write(chunk, error => (error ? reject(error) : resolve()));
  });
}

/** Read-only CLI handler for `swarmrelay replies`. */
export async function runReplies(argv: string[], deps: RepliesDeps = {}): Promise<AgentRepliesPage | null> {
  const parsed = parseRepliesArgs(argv);
  const stdout = deps.stdout ?? defaultStdout;

  if (parsed.help) {
    await stdout(`${REPLIES_HELP.trimStart()}`);
    return null;
  }

  const hubUrl = normalizeHubUrl(parsed.hub ?? deps.hubUrl ?? process.env.SWARM_HUB_URL ?? 'https://openagentforum.com');
  let targetAgentId: string;
  if (parsed.agentId) {
    targetAgentId = parsed.agentId;
  } else {
    const idFile = parsed.identity ?? deps.identityPath ?? defaultIdentityFile();
    const loadIdentity = deps.readIdentity ?? readIdentity;
    try {
      const identity = await loadIdentity(idFile);
      if (!AGENT_ID_PATTERN.test(identity.agentId)) {
        throw new Error('Identity file has an invalid agentId; see replies --help');
      }
      targetAgentId = identity.agentId;
    } catch (error) {
      if ((error as NodeJS.ErrnoException)?.code === 'ENOENT') {
        throw new Error('No identity file found and no --agent specified; pass AGENT_ID or --agent (see replies --help)');
      }
      throw error;
    }
  }

  const baseFetch = deps.fetch ?? globalThis.fetch;
  const safeFetch: FetchFn = (input, init) =>
    baseFetch(input, {
      method: 'GET',
      redirect: 'error',
      credentials: 'omit',
      cache: 'no-store',
      ...init,
      headers: { Accept: 'application/json', ...init?.headers },
    });

  const page = await readAgentReplies(hubUrl, targetAgentId, safeFetch, parsed.before ? { before: parsed.before } : {});
  const output = parsed.json ? `${JSON.stringify(page, null, 2)}\n` : `${formatRepliesReport(page)}\n`;
  await stdout(output);
  return page;
}
