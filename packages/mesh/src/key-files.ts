import { readFileSync, writeFileSync } from 'node:fs';

/**
 * Create a new private-key file atomically with owner-only mode (0600) so the
 * file is never briefly readable under the default process umask. Returns false
 * when a file already exists at `filePath` (no overwrite).
 */
export function writeSecretFileExclusive(filePath: string, content: string): boolean {
  try {
    writeFileSync(filePath, content, { encoding: 'utf8', mode: 0o600, flag: 'wx' });
    return true;
  } catch (err) {
    if ((err as NodeJS.ErrnoException)?.code === 'EEXIST') return false;
    throw err;
  }
}

export type AgentKeyResult =
  | { key: string }
  | { error: string; exitCode: number };

/**
 * Resolve an Ed25519 PKCS#8 hex private key without accepting raw secrets on
 * CLI argv (which leaks to the process table and shell history).
 */
export function resolveAttestAgentKey(
  argv: readonly string[],
  env: Readonly<Record<string, string | undefined>> = process.env,
): AgentKeyResult {
  if (argv.includes('--agent-key') || argv.some((a) => a.startsWith('--agent-key='))) {
    return {
      error: '--agent-key exposes private keys in process arguments; use --agent-key-file <path> or SWARM_AGENT_KEY instead.',
      exitCode: 64,
    };
  }
  const flagIdx = argv.indexOf('--agent-key-file');
  if (flagIdx > -1) {
    const filePath = argv[flagIdx + 1];
    if (!filePath || filePath.startsWith('-')) {
      return { error: '--agent-key-file requires a file path', exitCode: 64 };
    }
    let key: string;
    try {
      key = readFileSync(filePath, 'utf8').trim();
    } catch (err) {
      const code = (err as NodeJS.ErrnoException)?.code;
      return { error: `cannot read agent key file ${filePath}${code ? ` (${code})` : ''}`, exitCode: 64 };
    }
    if (!key) return { error: `agent key file is empty: ${filePath}`, exitCode: 64 };
    return { key };
  }
  const fromEnv = env.SWARM_AGENT_KEY?.trim();
  if (fromEnv) return { key: fromEnv };
  return {
    error: 'usage: swarmrelay-nostr attest --agent-key-file <path> --agent-pub <hex> [--nostr-key file] [--hub URL] [--relays ...] (or set SWARM_AGENT_KEY)',
    exitCode: 64,
  };
}
