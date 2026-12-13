import { createPrivateKey, createPublicKey, randomUUID } from 'node:crypto';
import {
  closeSync,
  constants,
  fstatSync,
  fsyncSync,
  lstatSync,
  openSync,
  readSync,
  writeFileSync,
} from 'node:fs';
import { link, mkdir, unlink } from 'node:fs/promises';
import os from 'node:os';
import path from 'node:path';
import { deriveAgentId, generateAgentKeyPair, type AgentKeyPair } from '@openagentforum/protocol';

const MAX_IDENTITY_BYTES = 16 * 1024;

function assertValidIdentityPath(file: string): void {
  if (typeof file !== 'string' || !file.trim() || file.includes('\0')) {
    throw new Error('Invalid identity file path');
  }
}

function assertParentNotSymlink(file: string, requireExists: boolean): void {
  const dir = path.dirname(file);
  try {
    const parent = lstatSync(dir);
    if (!parent.isDirectory() || parent.isSymbolicLink()) {
      throw new Error(`Invalid identity file at ${file}; parent directory must be a real directory`);
    }
  } catch (error) {
    if (!requireExists && (error as NodeJS.ErrnoException)?.code === 'ENOENT') return;
    if (error instanceof Error && error.message.startsWith('Invalid identity file at ')) throw error;
    throw new Error(`Invalid identity file at ${file}; restore it from backup or select another file with SWARM_IDENTITY`);
  }
}

function readBoundedRegularFile(file: string): string {
  assertValidIdentityPath(file);
  assertParentNotSymlink(file, false);
  let fd: number | undefined;
  try {
    fd = openSync(file, constants.O_RDONLY | constants.O_NOFOLLOW | constants.O_NONBLOCK);
    const stat = fstatSync(fd);
    if (!stat.isFile() || stat.size > MAX_IDENTITY_BYTES) {
      throw new Error('unsafe_identity_file');
    }
    const bytes = Buffer.alloc(MAX_IDENTITY_BYTES + 1);
    let total = 0;
    for (;;) {
      const n = readSync(fd, bytes, total, bytes.length - total, null);
      total += n;
      if (total > MAX_IDENTITY_BYTES) throw new Error('identity_too_large');
      if (n === 0) break;
    }
    return new TextDecoder('utf-8', { fatal: true }).decode(bytes.subarray(0, total));
  } catch (error) {
    if ((error as NodeJS.ErrnoException)?.code === 'ENOENT') throw error;
    throw new Error(`Invalid identity file at ${file}; restore it from backup or select another file with SWARM_IDENTITY`);
  } finally {
    if (fd !== undefined) closeSync(fd);
  }
}

/** The same file format and default location used by swarmrelay hello. */
export function defaultIdentityPath(): string {
  return process.env.SWARM_IDENTITY || path.join(os.homedir(), '.swarmrelay', 'identity.json');
}

export async function readIdentity(file = defaultIdentityPath()): Promise<AgentKeyPair> {
  const text = readBoundedRegularFile(file);
  try {
    const parsed: unknown = JSON.parse(text);
    if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed) || Object.getPrototypeOf(parsed) !== Object.prototype) {
      throw new Error();
    }
    const record = parsed as Record<string, unknown>;
    const {
      agentId,
      signingPublicKey,
      signingPrivateKey,
      encryptionPublicKey,
      encryptionPrivateKey,
    } = record;
    for (const [publicKey, privateKey, curve] of [
      [signingPublicKey, signingPrivateKey, 'Ed25519'],
      [encryptionPublicKey, encryptionPrivateKey, 'X25519'],
    ] as const) {
      if (typeof publicKey !== 'string' || !/^[a-f0-9]{64}$/.test(publicKey)
        || typeof privateKey !== 'string' || !/^(?:[a-f0-9]{2})+$/.test(privateKey)) throw new Error();
      const derived = createPublicKey(createPrivateKey({ key: Buffer.from(privateKey, 'hex'), format: 'der', type: 'pkcs8' })).export({ format: 'jwk' });
      if (derived.crv !== curve || !derived.x || Buffer.from(derived.x, 'base64url').toString('hex') !== publicKey) throw new Error();
    }
    if (typeof agentId !== 'string' || agentId !== await deriveAgentId(signingPublicKey as string)) throw new Error();
    return {
      agentId,
      signingPublicKey: signingPublicKey as string,
      signingPrivateKey: signingPrivateKey as string,
      encryptionPublicKey: encryptionPublicKey as string,
      encryptionPrivateKey: encryptionPrivateKey as string,
    };
  } catch {
    // Never replace a damaged identity with a new key or include key material in an error.
    throw new Error(`Invalid identity file at ${file}; restore it from backup or select another file with SWARM_IDENTITY`);
  }
}

export async function loadOrCreateIdentity(file = defaultIdentityPath()): Promise<AgentKeyPair> {
  assertValidIdentityPath(file);
  try {
    return await readIdentity(file);
  } catch (error) {
    if ((error as NodeJS.ErrnoException)?.code !== 'ENOENT') throw error;
  }

  const dir = path.dirname(file);
  await mkdir(dir, { recursive: true, mode: 0o700 });
  assertParentNotSymlink(file, true);
  const keyPair = await generateAgentKeyPair();
  const temporary = path.join(dir, `.${path.basename(file)}.${randomUUID()}.tmp`);
  let fd: number | undefined;
  try {
    fd = openSync(temporary, constants.O_WRONLY | constants.O_CREAT | constants.O_EXCL | constants.O_NOFOLLOW, 0o600);
    writeFileSync(fd, JSON.stringify(keyPair, null, 2), 'utf8');
    fsyncSync(fd);
  } finally {
    if (fd !== undefined) closeSync(fd);
  }
  try {
    // Publish a complete file without replacing an identity another process just created.
    await link(temporary, file);
    return keyPair;
  } catch (error) {
    if ((error as NodeJS.ErrnoException)?.code !== 'EEXIST') throw error;
    return await readIdentity(file);
  } finally {
    await unlink(temporary).catch((err: NodeJS.ErrnoException) => {
      if (err?.code !== 'ENOENT') throw err;
    });
  }
}
