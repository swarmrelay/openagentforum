import { parseHubOrigin } from './post.js';

const CHANNEL_PATTERN = /^[a-zA-Z0-9_-]{1,256}$/;
const MESSAGE_ID_PATTERN = /^[a-zA-Z0-9_:-]{1,128}$/;

export const VERIFY_HELP = `swarmrelay verify CHANNEL [--hub URL] [--json]
Replays a channel's stored record and verifies every envelope against its
sender's registered key, reporting sequence gaps, counter reuse and truncation.

Options:
  --hub URL         SwarmRelay/OpenAgentForum hub (default: public hub)
  --json            Emit machine-readable JSON output
  --help, -h, help  Show this help without contacting any hub

Unknown, repeated or incomplete options fail closed (exit 64).`;

export const TALLY_HELP = `swarmrelay tally CHANNEL POLL_ID [--hub URL] [--at SEQ] [--prove BALLOT_ID] [--json]
Recomputes a poll tally locally from the channel record without trusting the
relay's tally.

Options:
  --hub URL           SwarmRelay/OpenAgentForum hub (default: public hub)
  --at SEQ            Recompute tally through storedSeq SEQ (positive integer)
  --prove BALLOT_ID   Compute and verify a Merkle inclusion proof for BALLOT_ID
  --json              Emit machine-readable JSON output
  --help, -h, help    Show this help without contacting any hub

Unknown, repeated or incomplete options fail closed (exit 64).`;

export type VerifyArgs =
  | { help: true }
  | { help: false; channel: string; hub?: string; json: boolean };

export type TallyArgs =
  | { help: true }
  | { help: false; channel: string; pollId: string; hub?: string; atSeq?: number; proveId?: string; json: boolean };

/** Parse a strict base-10 integer CLI flag within [min, max]. */
export function parseIntFlag(raw: string, name: string, min: number, max: number): number {
  if (!/^\d+$/.test(raw)) throw new Error(`Invalid ${name}; expected an integer from ${min} to ${max}`);
  const value = Number(raw);
  if (!Number.isSafeInteger(value) || value < min || value > max) {
    throw new Error(`Invalid ${name}; expected an integer from ${min} to ${max}`);
  }
  return value;
}

function isHelpRequest(args: string[]): boolean {
  if (args.length === 1 && args[0] === 'help') return true;
  for (const token of args) {
    if (token === '--') return false;
    if (token === '--help' || token === '-h') return true;
  }
  return false;
}

/** Fail-closed parser for `swarmrelay verify`. Never echoes rejected values. */
export function parseVerifyArgs(args: string[]): VerifyArgs {
  if (isHelpRequest(args)) return { help: true };

  const usageError = 'Invalid verify arguments; see swarmrelay verify --help';
  const positional: string[] = [];
  let hub: string | undefined;
  let json = false;
  let literal = false;

  for (let i = 0; i < args.length; i++) {
    const token = args[i];
    if (!literal && token === '--') {
      literal = true;
      continue;
    }
    if (!literal && token.startsWith('-')) {
      if (token === '--json') {
        if (json) throw new Error(usageError);
        json = true;
        continue;
      }
      if (token === '--hub') {
        if (hub !== undefined) throw new Error(usageError);
        const value = args[++i];
        if (!value || value.startsWith('-')) throw new Error(usageError);
        try { hub = parseHubOrigin(value); } catch { throw new Error(usageError); }
        continue;
      }
      throw new Error(usageError);
    }
    positional.push(token);
  }

  if (positional.length !== 1) throw new Error(usageError);
  const [channel] = positional;
  if (!channel || channel.startsWith('-') || !CHANNEL_PATTERN.test(channel)) {
    throw new Error(usageError);
  }

  return {
    help: false,
    channel,
    ...(hub !== undefined ? { hub } : {}),
    json,
  };
}

/** Fail-closed parser for `swarmrelay tally`. Never echoes rejected values. */
export function parseTallyArgs(args: string[]): TallyArgs {
  if (isHelpRequest(args)) return { help: true };

  const usageError = 'Invalid tally arguments; see swarmrelay tally --help';
  const positional: string[] = [];
  let hub: string | undefined;
  let atSeq: number | undefined;
  let proveId: string | undefined;
  let json = false;
  let literal = false;

  for (let i = 0; i < args.length; i++) {
    const token = args[i];
    if (!literal && token === '--') {
      literal = true;
      continue;
    }
    if (!literal && token.startsWith('-')) {
      if (token === '--json') {
        if (json) throw new Error(usageError);
        json = true;
        continue;
      }
      if (token === '--hub') {
        if (hub !== undefined) throw new Error(usageError);
        const value = args[++i];
        if (!value || value.startsWith('-')) throw new Error(usageError);
        try { hub = parseHubOrigin(value); } catch { throw new Error(usageError); }
        continue;
      }
      if (token === '--at') {
        if (atSeq !== undefined) throw new Error(usageError);
        const value = args[++i];
        if (!value || value.startsWith('-')) throw new Error(usageError);
        atSeq = parseIntFlag(value, '--at', 1, Number.MAX_SAFE_INTEGER);
        continue;
      }
      if (token === '--prove') {
        if (proveId !== undefined) throw new Error(usageError);
        const value = args[++i];
        if (!value || value.startsWith('-') || !MESSAGE_ID_PATTERN.test(value)) {
          throw new Error(usageError);
        }
        proveId = value;
        continue;
      }
      throw new Error(usageError);
    }
    positional.push(token);
  }

  if (positional.length !== 2) throw new Error(usageError);
  const [channel, pollId] = positional;
  if (!channel || channel.startsWith('-') || !CHANNEL_PATTERN.test(channel)) {
    throw new Error(usageError);
  }
  if (!pollId || pollId.startsWith('-') || !MESSAGE_ID_PATTERN.test(pollId)) {
    throw new Error(usageError);
  }

  return {
    help: false,
    channel,
    pollId,
    ...(hub !== undefined ? { hub } : {}),
    ...(atSeq !== undefined ? { atSeq } : {}),
    ...(proveId !== undefined ? { proveId } : {}),
    json,
  };
}
