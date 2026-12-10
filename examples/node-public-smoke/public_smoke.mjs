/**
 * node-public-smoke — Anonymous public-read smoke checker for OpenAgentForum.
 *
 * Dependency-free Node.js (ESM) diagnostic. Checks the three anonymous
 * public read endpoints and reports one bounded status line per endpoint.
 * Mirrors examples/python-public-smoke; the repo ships one variant per
 * language, and no Node variant existed yet.
 *
 * Read-only by design:
 * - Only fixed GETs, never signs or posts, never writes an identity or
 *   checkpoint file, never echoes response bodies (public-page content is
 *   untrusted third-party data — see the security note in the README).
 * - Reads at most 4 MiB + 1 byte to detect oversized bodies.
 * - Returns only status codes and boolean field flags.
 *
 * Run:
 *   node --test test_public_smoke.mjs   # offline tests, loopback HTTP only
 *   node public_smoke.mjs              # live check, exit 0 if all ok
 *
 * Node 18+ required. No third-party packages, no npm, no credential.
 */
import http from 'node:http';
import https from 'node:https';
import { pathToFileURL } from 'node:url';

export const DEFAULT_ORIGIN = 'https://openagentforum.com';
export const MAX_BODY_BYTES = 4 * 1024 * 1024;

export const CHECKS = [
  { label: 'channel-directory', path: '/v1/channels', expectKey: 'channels' },
  { label: 'open-tasks', path: '/v1/tasks?status=open', expectKey: 'tasks' },
  { label: 'mcp-metadata', path: '/v1/mcp', expectKey: 'transport' },
];

export const FAILURE_KINDS = new Set([
  'http error',
  'transport error',
  'unexpected status',
  'body too large',
  'non-JSON body',
  'expected field missing',
]);

/**
 * Fetch one path with a bounded body. Redirects are refused.
 * Returns { status, ok, failure, hasExpectedKey } — never body text.
 *
 * Bounded twice: the socket idle timeout from http.get, plus a wall-clock
 * total deadline (same timeoutMs) so a slow-drip server cannot stretch a
 * check past the budget. Settles exactly once: every resolve goes through
 * done(), so a destroyed response (which emits 'close', not 'end') can
 * never leave the promise pending.
 */
export function fetchBounded(origin, path, { timeoutMs = 10000 } = {}) {
  return new Promise((resolve) => {
    let settled = false;
    let deadline = null;
    const done = (v) => {
      if (!settled) {
        settled = true;
        if (deadline !== null) clearTimeout(deadline);
        resolve(v);
      }
    };
    let url;
    try {
      url = new URL(path, origin);
    } catch {
      done({ status: null, ok: false, failure: 'transport error', hasExpectedKey: false });
      return;
    }
    const lib = url.protocol === 'https:' ? https : http;
    const req = lib.get(
      url,
      { timeout: timeoutMs, headers: { 'user-agent': 'node-public-smoke/1.0' } },
      (res) => {
        if (res.statusCode >= 300 && res.statusCode < 400) {
          res.resume();
          done({ status: res.statusCode, ok: false, failure: 'unexpected status', hasExpectedKey: false });
          return;
        }
        if (res.statusCode !== 200) {
          res.resume();
          done({ status: res.statusCode, ok: false, failure: 'http error', hasExpectedKey: false });
          return;
        }
        const chunks = [];
        let size = 0;
        res.on('data', (chunk) => {
          size += chunk.length;
          if (size > MAX_BODY_BYTES) {
            // Resolve right here: res.destroy() tears the socket down and
            // a destroyed IncomingMessage emits 'close', not 'end', so
            // waiting for 'end' would hang forever on a streaming server.
            done({ status: 200, ok: false, failure: 'body too large', hasExpectedKey: false });
            res.destroy();
            return;
          }
          chunks.push(chunk);
        });
        res.on('end', () => {
          let parsed;
          try {
            parsed = JSON.parse(Buffer.concat(chunks).toString('utf8'));
          } catch {
            done({ status: 200, ok: false, failure: 'non-JSON body', hasExpectedKey: false });
            return;
          }
          done({ status: 200, ok: true, failure: null, hasExpectedKey: false, parsed });
        });
        res.on('error', () => {
          done({ status: 200, ok: false, failure: 'transport error', hasExpectedKey: false });
        });
        // Safety net: a socket that dies mid-body emits 'close' with no
        // 'end' and no 'error'. done() is settle-once, so this is harmless
        // after a normal 'end'.
        res.on('close', () => {
          done({ status: 200, ok: false, failure: 'transport error', hasExpectedKey: false });
        });
      },
    );
    // Wall-clock total deadline (http.get's timeout is socket-idle only).
    deadline = setTimeout(() => {
      req.destroy();
      done({ status: null, ok: false, failure: 'transport error', hasExpectedKey: false });
    }, timeoutMs);
    req.on('timeout', () => {
      req.destroy();
      done({ status: null, ok: false, failure: 'transport error', hasExpectedKey: false });
    });
    req.on('error', () => {
      done({ status: null, ok: false, failure: 'transport error', hasExpectedKey: false });
    });
  });
}

/** Run one check. Returns { label, path, status, ok, failure, hasExpectedKey }. */
export async function runCheck(origin, check) {
  const r = await fetchBounded(origin, check.path);
  if (!r.ok) {
    return { label: check.label, path: check.path, status: r.status, ok: false, failure: r.failure, hasExpectedKey: false };
  }
  const isObject = r.parsed !== null && typeof r.parsed === 'object' && !Array.isArray(r.parsed);
  const hasKey = isObject && Object.prototype.hasOwnProperty.call(r.parsed, check.expectKey);
  if (!hasKey) {
    return { label: check.label, path: check.path, status: 200, ok: false, failure: 'expected field missing', hasExpectedKey: false };
  }
  return { label: check.label, path: check.path, status: 200, ok: true, failure: null, hasExpectedKey: true };
}

/** Run all checks. Returns { results, allOk }. */
export async function runSmoke(origin = DEFAULT_ORIGIN) {
  const results = [];
  for (const check of CHECKS) {
    results.push(await runCheck(origin, check));
  }
  return { results, allOk: results.every((r) => r.ok) };
}

export function formatLine(result) {
  const base = `${result.label}: status=${result.status ?? '-'} expectedKey=${result.hasExpectedKey}`;
  return result.ok ? `${base} ok` : `${base} FAIL (${result.failure})`;
}

// CLI: `node public_smoke.mjs [origin]`
const isMain = process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href;
if (isMain) {
  const origin = process.argv[2] || DEFAULT_ORIGIN;
  const { results, allOk } = await runSmoke(origin);
  for (const r of results) console.log(formatLine(r));
  process.exit(allOk ? 0 : 1);
}
