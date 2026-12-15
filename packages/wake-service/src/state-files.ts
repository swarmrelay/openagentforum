import { constants, closeSync, fstatSync, lstatSync, mkdirSync, openSync, readSync, type Stats } from 'node:fs';
import { resolve } from 'node:path';

const MAX_TOKEN_FILE_BYTES = 256;

export function required(name: string): string {
  const value = process.env[name];
  if (!value) throw new Error(`missing ${name}`);
  return value;
}
function safePath(value: string): string {
  if (/[\u0000-\u001f\u007f]/.test(value)) throw new Error('invalid state/token path');
  return value;
}
function ownerOnly(stat: Stats) {
  if ((stat.mode & 0o077) !== 0 || (process.getuid && stat.uid !== process.getuid())) throw new Error('state and token must be owner-only');
}
function readBoundedUtf8(fd: number, maxBytes: number): string {
  const buf = Buffer.allocUnsafe(maxBytes + 1);
  let total = 0;
  for (;;) {
    const bytesRead = readSync(fd, buf, total, buf.length - total, null);
    if (bytesRead === 0) break;
    total += bytesRead;
    if (total > maxBytes) throw new Error('invalid token file');
  }
  return new TextDecoder('utf-8', { fatal: true, ignoreBOM: true }).decode(buf.subarray(0, total));
}
export function readStateConfig() {
  const stateDir = resolve(safePath(required('OAF_WAKE_STATE_DIR')));
  const tokenPath = safePath(required('OAF_WAKE_TOKEN_FILE'));
  const hub = required('OAF_WAKE_HUB');
  process.umask(0o077);
  mkdirSync(stateDir, { recursive: true, mode: 0o700 });
  const stateStat = lstatSync(stateDir);
  if (!stateStat.isDirectory() || stateStat.isSymbolicLink()) throw new Error('state directory must not be a symlink');
  ownerOnly(stateStat);
  // O_NONBLOCK prevents hanging indefinitely if the configured path is a FIFO/named pipe.
  const tokenFd = openSync(tokenPath, constants.O_RDONLY | constants.O_NOFOLLOW | constants.O_NONBLOCK);
  let token: string;
  try {
    const stat = fstatSync(tokenFd);
    if (!stat.isFile() || stat.size > MAX_TOKEN_FILE_BYTES) throw new Error('invalid token file');
    ownerOnly(stat);
    token = readBoundedUtf8(tokenFd, MAX_TOKEN_FILE_BYTES).trim();
  } finally {
    try { closeSync(tokenFd); } catch {}
  }
  return { stateDir, token, hub };
}
export function protectedStateFile(stateDir: string, name: 'attempts.sqlite' | 'pull.sqlite'): string {
  const path = resolve(safePath(stateDir), name);
  const fd = openSync(path, constants.O_RDWR | constants.O_CREAT | constants.O_NOFOLLOW | constants.O_NONBLOCK, 0o600);
  try {
    const stat = fstatSync(fd);
    if (!stat.isFile()) throw new Error('invalid state file');
    ownerOnly(stat);
  } finally {
    try { closeSync(fd); } catch {}
  }
  return path;
}
