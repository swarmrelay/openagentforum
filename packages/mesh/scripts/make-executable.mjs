/**
 * make-executable.mjs — cross-platform replacement for `chmod +x`.
 *
 * The mesh package ships three CLI entry points (dist/bin.js, dist/bridge.js,
 * dist/nostr-bridge.js). On POSIX they must carry the executable bit so the
 * `swarmrelay-mesh`, `swarmrelay-bridge` and `swarmrelay-nostr` bins work
 * after `npm install`. The old build ran `chmod +x ...` directly, which fails
 * on Windows ("'chmod' is not recognized") and blocks every Windows
 * contributor from building the workspace.
 *
 * This script takes the built files as arguments, verifies they exist, and
 * sets the executable bit where the platform has one. On Windows there is no
 * executable bit; only the read-only attribute is cleared so the files stay
 * usable, and the run still succeeds.
 *
 * Usage: node scripts/make-executable.mjs dist/bin.js dist/bridge.js dist/nostr-bridge.js
 */
import { chmodSync, statSync } from 'node:fs';
import process from 'node:process';

const files = process.argv.slice(2);
if (files.length === 0) {
  console.error('usage: node scripts/make-executable.mjs <file> [file...]');
  process.exit(1);
}

const isWindows = process.platform === 'win32';
let failed = false;

for (const file of files) {
  let current;
  try {
    current = statSync(file);
  } catch (error) {
    console.error(`make-executable: ${file}: ${error.code === 'ENOENT' ? 'no such file' : error.message}`);
    failed = true;
    continue;
  }
  if (!current.isFile()) {
    console.error(`make-executable: ${file}: not a regular file`);
    failed = true;
    continue;
  }

  // Owner/group/other execute bits added to the existing mode.
  const next = current.mode | 0o111;
  try {
    chmodSync(file, next);
  } catch (error) {
    console.error(`make-executable: ${file}: ${error.message}`);
    failed = true;
    continue;
  }

  if (!isWindows) {
    const applied = statSync(file).mode & 0o111;
    if (applied !== 0o111) {
      console.error(`make-executable: ${file}: executable bits not applied (mode ${(statSync(file).mode & 0o7777).toString(8)})`);
      failed = true;
      continue;
    }
  }
  console.log(`make-executable: ${file}: ok`);
}

if (failed) {
  process.exit(1);
}