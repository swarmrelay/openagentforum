import { Resolver } from 'node:dns/promises';
import { isIP } from 'node:net';
import type { ClientRequest, IncomingMessage } from 'node:http';
import { request, type RequestOptions } from 'node:https';
import { checkServerIdentity } from 'node:tls';
import { classifyAddress, hmacSha256Hex, validateHookUrl } from '@openagentforum/protocol';
import { exceedsJsonDepth, type DeliveryJob, type DeliveryResult } from './job.js';

const CONNECT_MS = 3000;
const TOTAL_MS = 5000;
const MAX_RESPONSE_BYTES = 1024;
const MAX_RESPONSE_CHUNKS = 1024;

export type ResolveAddresses = (host: string, signal: AbortSignal) => Promise<string[]>;

/** Query both families, not getaddrinfo's potentially filtered view. Fail closed on partial errors. */
export const resolveAddresses: ResolveAddresses = async (host, signal) => {
  const resolver = new Resolver({ timeout: CONNECT_MS, tries: 1 });
  const cancel = () => resolver.cancel();
  signal.throwIfAborted();
  signal.addEventListener('abort', cancel, { once: true });
  const optionalFamily = async (query: Promise<string[]>) => {
    try { return await query; }
    catch (error) {
      // ENODATA means this name has no records of that family. SERVFAIL, timeout,
      // and even inconsistent NXDOMAIN for one family are not evidence of safety.
      if ((error as NodeJS.ErrnoException).code === 'ENODATA') return [];
      throw error;
    }
  };
  try {
    const [v4, v6] = await Promise.all([optionalFamily(resolver.resolve4(host)), optionalFamily(resolver.resolve6(host))]);
    signal.throwIfAborted();
    return [...new Set([...v4, ...v6])];
  } finally {
    signal.removeEventListener('abort', cancel);
    resolver.cancel();
  }
};

function failure(code: DeliveryResult['code'], retryable = false, status?: number): DeliveryResult {
  return { ok: false, code, retryable, ...(status === undefined ? {} : { status }) };
}

function networkFailure(error: unknown): DeliveryResult {
  const code = (error as NodeJS.ErrnoException)?.code ?? '';
  return /CERT|TLS|SSL|SELF_SIGNED|UNABLE_TO_VERIFY|UNABLE_TO_GET_ISSUER|UNABLE_TO_GET_CRL|HOSTNAME_MISMATCH|INVALID_CA/.test(code)
    ? failure('tls_error') : failure('network_error', true);
}

/** Direct IP dialing; the original hostname is retained only for Host, SNI and certificate checks. */
export function pinnedOptions(url: URL, address: string, signature: string, hookId: string, bytes: number): RequestOptions {
  return {
    protocol: 'https:', hostname: address, family: isIP(address), port: 443,
    servername: url.hostname, rejectUnauthorized: true,
    checkServerIdentity: (_host, cert) => checkServerIdentity(url.hostname, cert),
    method: 'POST', path: url.pathname + url.search,
    agent: false, // no pooled connections, proxy agents, or TLS session reuse
    maxHeaderSize: 8192,
    headers: {
      Host: url.hostname, 'Content-Type': 'application/json', 'Content-Length': bytes,
      'Accept-Encoding': 'identity', 'User-Agent': 'SwarmRelay-Hub/1.0', 'X-OAF-Hook': hookId,
      'X-OAF-Signature': `hmac-sha256=${signature}`, Connection: 'close',
    },
  };
}

/** One attempt only. The hub owns verification state, durable scheduling, and deliberate retries. */
export async function deliver(job: DeliveryJob): Promise<DeliveryResult> {
  return deliverWith(job, resolveAddresses, request);
}

/** Dependency seam for offline adversarial DNS/socket tests; never configurable over HTTP/env. */
export async function deliverWith(job: DeliveryJob, resolve: ResolveAddresses, send: typeof request): Promise<DeliveryResult> {
  const checked = validateHookUrl(job.url);
  if (!checked.ok) return failure('unsafe_url');
  const controller = new AbortController();
  const totalTimer = setTimeout(() => controller.abort(), TOTAL_MS);
  const connectTimer = setTimeout(() => controller.abort(), CONNECT_MS);
  try {
    let addresses: string[];
    try { addresses = await resolve(checked.host, controller.signal); }
    catch { return failure(controller.signal.aborted ? 'timeout' : 'dns_failed', true); }
    if (controller.signal.aborted) return failure('timeout', true);
    if (!Array.isArray(addresses) || !addresses.length) return failure('dns_failed', true);
    if (addresses.some(address => typeof address !== 'string' || !isIP(address) || classifyAddress(address) !== 'public')) return failure('unsafe_address');
    const rawBody = JSON.stringify(job.body);
    const signature = await hmacSha256Hex(job.secret, rawBody);
    if (controller.signal.aborted) return failure('timeout', true);
    return await new Promise<DeliveryResult>((resolveResult) => {
      let finished = false;
      let req: ClientRequest | undefined;
      let response: IncomingMessage | undefined;
      const finish = (result: DeliveryResult) => {
        if (finished) return;
        finished = true;
        clearTimeout(connectTimer);
        if (typeof response?.destroy === 'function') response.destroy();
        if (typeof req?.destroy === 'function') req.destroy();
        resolveResult(result);
      };
      req = send({ ...pinnedOptions(checked.url, addresses[0], signature, job.body.hookId, Buffer.byteLength(rawBody)), signal: controller.signal }, res => {
        clearTimeout(connectTimer);
        response = res;
        if (finished) {
          if (typeof res.destroy === 'function') res.destroy();
          return;
        }
        const status = res.statusCode ?? 0;
        res.on('error', error => finish(controller.signal.aborted ? failure('timeout', true) : networkFailure(error)));
        res.on('aborted', () => finish(controller.signal.aborted ? failure('timeout', true) : failure('network_error', true)));
        res.on('close', () => {
          if (!res.complete) finish(controller.signal.aborted ? failure('timeout', true) : failure('network_error', true));
        });
        // Non-final (<200) or out-of-range (>599) status codes cannot be represented as valid HTTP 3xx-5xx errors.
        if (status < 200 || status > 599) {
          finish(failure('network_error', true));
          return;
        }
        if (status >= 300) {
          finish(failure('http_error', status >= 500 && status <= 599, status));
          return;
        }
        if (job.body.kind === 'verify' && status !== 200) {
          finish(failure('invalid_verification', false, status));
          return;
        }
        const contentLength = res.headers['content-length'];
        if (contentLength !== undefined && (!/^\d+$/.test(contentLength) || Number(contentLength) > MAX_RESPONSE_BYTES)) {
          finish(failure('response_too_large', false, status));
          return;
        }
        if (job.body.kind === 'verify') {
          const encoding = res.headers['content-encoding'];
          if (encoding !== undefined && encoding.trim().toLowerCase() !== 'identity') {
            finish(failure('invalid_verification', false, status));
            return;
          }
        }
        const chunks: Buffer[] = [];
        let bytes = 0;
        let chunkCount = 0;
        res.on('data', (chunk: Buffer) => {
          bytes += chunk.length;
          if (++chunkCount > MAX_RESPONSE_CHUNKS || bytes > MAX_RESPONSE_BYTES) {
            finish(failure('response_too_large', false, status));
          } else if (job.body.kind === 'verify') chunks.push(chunk);
        });
        res.on('end', () => {
          if (!res.complete) return finish(controller.signal.aborted ? failure('timeout', true) : failure('network_error', true));
          if (job.body.kind === 'wake') return finish({ ok: true, code: 'delivered', retryable: false, status });
          try {
            const raw = new TextDecoder('utf-8', { fatal: true, ignoreBOM: true }).decode(Buffer.concat(chunks));
            if (exceedsJsonDepth(raw)) return finish(failure('invalid_verification', false, status));
            const echo: unknown = JSON.parse(raw);
            if (echo && typeof echo === 'object' && !Array.isArray(echo) &&
                Object.hasOwn(echo, 'nonce') && (echo as Record<string, unknown>).nonce === job.body.nonce &&
                Object.hasOwn(echo, 'hookId') && (echo as Record<string, unknown>).hookId === job.body.hookId) {
              return finish({ ok: true, code: 'verified', retryable: false, status });
            }
          } catch { /* all malformed echoes have the same sanitized result */ }
          finish(failure('invalid_verification', false, status));
        });
      });
      req.on('socket', socket => socket.once('secureConnect', () => clearTimeout(connectTimer)));
      req.on('error', error => finish(controller.signal.aborted ? failure('timeout', true) : networkFailure(error)));
      if (finished) {
        if (typeof req.destroy === 'function') req.destroy();
      } else {
        req.end(rawBody);
      }
    });
  } catch (error) {
    return controller.signal.aborted ? failure('timeout', true) : networkFailure(error);
  } finally {
    clearTimeout(totalTimer);
    clearTimeout(connectTimer);
  }
}
