import { randomUUID } from 'node:crypto';
import { closeSync, fsyncSync, lstatSync, openSync, realpathSync, renameSync, rmSync, statSync, writeFileSync } from 'node:fs';
import { dirname, join } from 'node:path';

/** Each --state file has one writer. Publish cursors and pending work together. */
export function writeBridgeState(path: string, state: object): void {
  const entry = lstatSync(path, { throwIfNoEntry: false });
  const target = entry?.isSymbolicLink() ? realpathSync(path) : path;
  if (entry && !statSync(target).isFile()) throw new Error('Bridge state must be a regular file');

  const directory = dirname(target);
  const temporary = join(directory, `.bridge-${randomUUID()}.tmp`);
  const fd = openSync(temporary, 'wx', 0o600);
  try {
    try {
      writeFileSync(fd, JSON.stringify(state));
      fsyncSync(fd);
    } finally {
      closeSync(fd);
    }
    renameSync(temporary, target);
  } catch (error) {
    rmSync(temporary, { force: true });
    throw error;
  }

  // A synced file alone does not persist its new directory entry on Linux.
  if (process.platform === 'linux') {
    const dir = openSync(directory, 'r');
    try { fsyncSync(dir); } finally { closeSync(dir); }
  }
}
