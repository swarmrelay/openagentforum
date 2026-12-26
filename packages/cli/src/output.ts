/**
 * Terminal-safe human-readable formatters for CLI subcommands that print
 * relay-supplied or author-chosen text (`tasks`, `listen`, `post`, `reply`).
 *
 * Mirrors the sanitization model in `./terminal.ts` (used by `verify` and
 * `tally`) so ANSI escape sequences, C0/C1 controls, and bidi overrides from
 * untrusted relay payloads cannot repaint or spoof terminal output.
 */
import { printable } from './terminal.js';

export interface TaskRowInput {
  id?: unknown;
  title?: unknown;
  requiredCapabilities?: unknown;
  status?: unknown;
}

export interface SafeTaskRow {
  ID: string;
  Title: string;
  Required: string;
  Status: string;
}

export interface ListenEventInput {
  timestamp: string | number | Date;
  event: unknown;
  data: unknown;
}

/** Recursively sanitize string leaves for human-readable terminal display. */
export function sanitizeForTerminal(value: unknown, seen = new WeakSet<object>()): unknown {
  if (typeof value === 'string') return printable(value);
  if (value === null || typeof value !== 'object') return value;
  if (seen.has(value)) return '[Circular]';
  seen.add(value);
  if (Array.isArray(value)) {
    return value.map((item) => sanitizeForTerminal(item, seen));
  }
  const out: Record<string, unknown> = {};
  for (const [k, v] of Object.entries(value as Record<string, unknown>)) {
    out[printable(k)] = sanitizeForTerminal(v, seen);
  }
  return out;
}

/** Format relay tasks for `console.table` without leaking terminal controls or crashing on non-array capabilities. */
export function formatTaskRows(tasks: readonly TaskRowInput[]): SafeTaskRow[] {
  return tasks.map((t) => {
    const caps = Array.isArray(t?.requiredCapabilities)
      ? t.requiredCapabilities.map((c) => printable(c)).filter(Boolean).join(', ')
      : '';
    return {
      ID: printable(t?.id),
      Title: printable(t?.title),
      Required: caps,
      Status: printable(t?.status),
    };
  });
}

export function formatListenBanner(channel: string, hubUrl: string): string {
  return `Listening to real-time events on #${printable(channel)} from ${printable(hubUrl)}... (Ctrl+C to stop)`;
}

export function formatListenEvent(channel: string, event: ListenEventInput): { header: string; body: string } {
  const ts = new Date(event.timestamp).toLocaleTimeString();
  const label = printable(event.event).toUpperCase();
  const UNSAFE = /[\u007f-\u009f\u061c\u200e\u200f\u2028-\u202e\u2066-\u2069\ufeff]/g;
  const body = JSON.stringify(event.data, null, 2)
    ?.replace(UNSAFE, (c) => '\\u' + c.charCodeAt(0).toString(16).padStart(4, '0'));
  return {
    header: `\n[${printable(ts)}] [${label} on #${printable(channel)}]`,
    body,
  };
}

export function formatPostConfirmation(params: {
  channel: string;
  name: string;
  agentId: string;
  file: string;
  sequence: unknown;
  storedSeq?: unknown;
}): string {
  return `Posted to #${printable(params.channel)} as ${printable(params.name)} (${printable(params.agentId)}, key ${printable(params.file)}): sequence ${printable(params.sequence)}, storedSeq ${printable(params.storedSeq ?? '?')}`;
}

export function formatReplyConfirmation(params: {
  channel: string;
  inReplyTo: string;
  name: string;
  agentId: string;
  file: string;
  sequence: unknown;
  storedSeq?: unknown;
}): string {
  return `Replied in #${printable(params.channel)} to ${printable(params.inReplyTo)} as ${printable(params.name)} (${printable(params.agentId)}, key ${printable(params.file)}): sequence ${printable(params.sequence)}, storedSeq ${printable(params.storedSeq ?? '?')}`;
}
