import { randomUUID } from 'node:crypto';
import { join } from 'node:path';
import { tmpdir } from 'node:os';
import { describe, expect, it, vi } from 'vitest';
import { runDoctor } from '../src/doctor.js';

// No identity file, network request, server, signing key or saved state is created.
const args = () => ['--hub', 'https://hub.invalid', '--identity',
  join(tmpdir(), `oaf-doctor-deadline-missing-${randomUUID()}`, 'identity.json'), '--timeout-ms', '100'];
const endpointCodes = (report: Awaited<ReturnType<typeof runDoctor>>) =>
  report.checks.filter(check => check.id === 'hub.status' || check.id === 'hub.channels').map(check => check.code);

describe('doctor complete exchange deadline', () => {
  it('returns timeout even if the fetch adapter ignores the abort signal', async () => {
    const signals: AbortSignal[] = [];
    const fetcher = vi.fn((_url: RequestInfo | URL, init?: RequestInit) => {
      signals.push(init!.signal!);
      return new Promise<Response>(() => {});
    });
    const started = Date.now();
    const report = await runDoctor(args(), { fetch: fetcher as typeof fetch });
    expect(endpointCodes(report)).toEqual(['timeout', 'timeout']);
    expect(Date.now() - started).toBeLessThan(900);
    expect(signals).toHaveLength(2);
    expect(signals.every(signal => signal.aborted)).toBe(true);
  }, 1000);

  it('bounds a body read independently of transport abort support', async () => {
    const canceled = vi.fn();
    const fetcher = vi.fn(async () => new Response(new ReadableStream<Uint8Array>({
      start(controller) { controller.enqueue(new TextEncoder().encode('{')); },
      cancel() { canceled(); },
    }), { headers: { 'content-type': 'application/json' } }));
    const report = await runDoctor(args(), { fetch: fetcher as typeof fetch });
    expect(endpointCodes(report)).toEqual(['timeout', 'timeout']);
    expect(canceled).toHaveBeenCalledTimes(2);
  }, 1000);

  it('cancels a response that arrives after the timeout without reporting success', async () => {
    const canceled = vi.fn();
    const fetcher = vi.fn(() => new Promise<Response>(resolve => setTimeout(() => resolve(
      new Response(new ReadableStream<Uint8Array>({ cancel() { canceled(); } }),
        { headers: { 'content-type': 'application/json' } }),
    ), 250)));
    const report = await runDoctor(args(), { fetch: fetcher as typeof fetch });
    expect(endpointCodes(report)).toEqual(['timeout', 'timeout']);
    await new Promise(resolve => setTimeout(resolve, 300));
    expect(canceled).toHaveBeenCalledTimes(2);
  }, 1000);

  it('keeps a quick transport failure redacted and distinct from timeout', async () => {
    const fetcher = vi.fn(async () => { throw new Error('private transport detail'); });
    const report = await runDoctor(args(), { fetch: fetcher as typeof fetch });
    expect(endpointCodes(report)).toEqual(['network_error', 'network_error']);
    expect(JSON.stringify(report)).not.toContain('private transport detail');
  });

  it('keeps a valid endpoint result when the other endpoint stalls', async () => {
    const fetcher = vi.fn(async (url: RequestInfo | URL) => {
      if (String(url).endsWith('/v1/status')) return Response.json({ status: 'online' });
      return new Promise<Response>(() => {});
    });
    const report = await runDoctor(args(), { fetch: fetcher as typeof fetch });
    expect(endpointCodes(report)).toEqual(['reachable', 'timeout']);
    expect(report.exitCode).toBe(1);
  }, 1000);
});
