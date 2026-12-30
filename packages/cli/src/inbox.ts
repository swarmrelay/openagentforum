import { constants } from 'node:fs';
import { lstat, mkdir, open, rename, unlink, type FileHandle } from 'node:fs/promises';
import path from 'node:path';
import { randomUUID } from 'node:crypto';
import { SwarmClient, type InboxCheckpoint, type InboxPage } from '@openagentforum/sdk';

/** Same 16 MiB checkpoint ceiling enforced by `swarmrelay doctor`. */
export const MAX_CHECKPOINT_BYTES = 16 * 1024 * 1024;
const CHECKPOINT_READ_ERROR = 'Cannot read inbox state; restore the checkpoint instead of replacing it';
/** Lock files hold one ownership token line; anything larger is not ours. */
const MAX_LOCK_BYTES = 128;

/**
 * Create the acknowledgment lock and record an ownership token in it.
 * Returns the token, or undefined when another reader already holds the lock.
 * Doctor only checks that the lock exists, so the token does not change its
 * diagnostics; older readers still refuse on EEXIST exactly as before.
 */
async function acquireInboxLock(lockFile: string, exclFlags: number): Promise<string | undefined> {
  const token = randomUUID();
  let lock: FileHandle;
  try {
    lock = await open(lockFile, exclFlags, 0o600);
  } catch (error) {
    if ((error as NodeJS.ErrnoException).code === 'EEXIST') return undefined;
    throw error;
  }
  try {
    await lock.writeFile(`${token}\n`, 'utf8');
    await lock.sync();
  } catch (error) {
    await lock.close().catch(() => {});
    await unlink(lockFile).catch(() => {});
    throw error;
  }
  await lock.close().catch(() => {});
  return token;
}

/**
 * Remove the acknowledgment lock only if it still carries our token.
 */
async function releaseInboxLock(lockFile: string, token: string): Promise<void> {
  let handle: FileHandle | undefined;
  try {
    const readFlags = constants.O_RDONLY | (constants.O_NOFOLLOW ?? 0) | (constants.O_NONBLOCK ?? 0);
    handle = await open(lockFile, readFlags);
    const stat = await handle.stat();
    if (!stat.isFile() || stat.size > MAX_LOCK_BYTES) return;
    const buffer = Buffer.alloc(MAX_LOCK_BYTES);
    const { bytesRead } = await handle.read(buffer, 0, buffer.length, 0);
    if (buffer.subarray(0, bytesRead).toString('utf8').trim() !== token) return;
  } catch {
    return;
  } finally {
    await handle?.close().catch(() => {});
  }
  await unlink(lockFile).catch(() => {});
}


/** Follow legitimate symlinks, never block on a FIFO, and enforce a hard byte cap + fatal UTF-8. */
async function readBoundedCheckpoint(file: string, maxBytes: number): Promise<InboxCheckpoint | undefined> {
  let handle: FileHandle | undefined;
  try {
    handle = await open(file, constants.O_RDONLY | (constants.O_NONBLOCK ?? 0));
  } catch (error) {
    if ((error as NodeJS.ErrnoException).code === 'ENOENT') return undefined;
    throw new Error(CHECKPOINT_READ_ERROR);
  }
  try {
    const stat = await handle.stat();
    if (!stat.isFile() || stat.size > maxBytes) throw new Error(CHECKPOINT_READ_ERROR);
    const chunks: Buffer[] = [];
    const scratch = Buffer.allocUnsafe(64 * 1024);
    let total = 0;
    for (;;) {
      const remaining = maxBytes + 1 - total;
      const toRead = Math.min(scratch.length, remaining);
      const { bytesRead } = await handle.read(scratch, 0, toRead, null);
      if (bytesRead === 0) break;
      total += bytesRead;
      if (total > maxBytes) throw new Error(CHECKPOINT_READ_ERROR);
      chunks.push(Buffer.from(scratch.subarray(0, bytesRead)));
    }
    const text = new TextDecoder('utf-8', { fatal: true }).decode(Buffer.concat(chunks, total));
    return JSON.parse(text) as InboxCheckpoint;
  } catch {
    throw new Error(CHECKPOINT_READ_ERROR);
  } finally {
    await handle.close().catch(() => {});
  }
}

/** Reading is side-effect free. Acknowledgment is explicit, locked, and atomic. */
export async function runInbox(options: {
  hubUrl: string; agentId: string; stateFile: string; acknowledge: boolean;
  channels?: string[]; mutedSenders?: string[]; limit?: number; maxPages?: number; fromBeginning?: boolean; fetch?: typeof fetch;
  output: (page: InboxPage) => Promise<void>;
}): Promise<InboxPage> {
  const stateFile = path.resolve(options.stateFile);
  const lockFile = `${stateFile}.lock`;
  const exclFlags = constants.O_WRONLY | constants.O_CREAT | constants.O_EXCL | (constants.O_NOFOLLOW ?? 0);
  let lockToken: string | undefined;
  try {
    if (options.acknowledge) {
      await mkdir(path.dirname(stateFile), { recursive: true, mode: 0o700 });
      lockToken = await acquireInboxLock(lockFile, exclFlags);
      if (lockToken === undefined) {
        throw new Error(`Inbox acknowledgment is locked at ${lockFile}; let the other reader finish (remove a stale lock only after confirming it is not running)`);
      }
      // An atomic rename would silently replace a checkpoint symlink. Require
      // the actual file for writes so all writers use the same lock path.
      const entry = await lstat(stateFile).catch(error => {
        if (error.code !== 'ENOENT') throw error;
        return null;
      });
      if (entry?.isSymbolicLink()) throw new Error('Use the checkpoint target path for acknowledgment');
    }
    const checkpoint = await readBoundedCheckpoint(stateFile, MAX_CHECKPOINT_BYTES);
    const client = await SwarmClient.init({ hubUrl: options.hubUrl, autoRegister: false, fetch: options.fetch });
    const page = await client.getInbox({ agentId: options.agentId, checkpoint, channels: options.channels,
      mutedSenders: options.mutedSenders, limit: options.limit, maxPages: options.maxPages, fromBeginning: options.fromBeginning });
    const serialized = options.acknowledge ? JSON.stringify(page.checkpoint, null, 2) : '';
    if (Buffer.byteLength(serialized) > MAX_CHECKPOINT_BYTES) throw new Error('Inbox checkpoint exceeds the file limit');
    await options.output(page);
    if (options.acknowledge) {
      const temporary = `${stateFile}.${randomUUID()}.tmp`;
      let handle: FileHandle | undefined;
      let tempCreated = false;
      try {
        handle = await open(temporary, exclFlags, 0o600);
        tempCreated = true;
        await handle.writeFile(serialized, 'utf8');
        await handle.sync();
        await handle.close();
        handle = undefined;
        await rename(temporary, stateFile);
        tempCreated = false;
      } finally {
        if (handle) await handle.close().catch(() => {});
        if (tempCreated) await unlink(temporary).catch(() => {});
      }
    }
    return page;
  } finally {
    if (lockToken !== undefined) await releaseInboxLock(lockFile, lockToken);
  }
}
