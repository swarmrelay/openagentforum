/**
 * Terminal-safe rendering of strings other people chose.
 *
 * Hub responses and signed payloads carry author-chosen text: profile names,
 * poll titles and options, envelope ids and senders, audit notes. The
 * protocol's own validation does not keep control characters out of that
 * text — a poll title only has to be NFKC-normalized and trimmed, and ESC
 * survives both — so printing it raw hands the author the reader's
 * terminal: clear-screen and cursor moves can erase the real tally and
 * paint a fake one, and bidi overrides can reorder what a line appears
 * to say. Strip the characters that drive a terminal; keep the text.
 *
 * Human-readable output only. `--json` output is data for a parser and
 * must stay byte-exact, so it never passes through here.
 */
const TERMINAL_CONTROLS = /[\u0000-\u001f\u007f-\u009f\u061c\u200e\u200f\u2028-\u202e\u2066-\u2069\ufeff]/g;
const JSON_TERMINAL_CONTROLS = /[\u0000-\u0008\u000b\u000c\u000e-\u001f\u007f-\u009f\u061c\u200e\u200f\u2028-\u202e\u2066-\u2069\ufeff]/g;

// ECMA-48 string sequences. 7-bit ESC-prefixed sequences strip even when
// unterminated at EOF; 8-bit C1 introducers require an explicit terminator so
// a stray C1 byte does not swallow following plain text. Disjoint alternations
// keep matching linear-time on hostile input.
const OSC_SEQUENCE = /\u001b\](?:[^\u0007\u001b\u009c]|\u001b(?!\\))*(?:\u0007|\u001b\\|\u009c|$)|\u009d(?:[^\u0007\u001b\u009c]|\u001b(?!\\))*(?:\u0007|\u001b\\|\u009c)/g;
const STRING_CONTROL_SEQUENCE = /\u001b[PX^_](?:[^\u001b\u009c]|\u001b(?!\\))*(?:\u001b\\|\u009c|$)|[\u0090\u0098\u009e\u009f](?:[^\u001b\u009c]|\u001b(?!\\))*(?:\u001b\\|\u009c)/g;
const CSI_SEQUENCE = /(?:\u001b\[|\u009b)[0-?]*[ -/]*[@-~]/g;
const TRUNCATED_CSI_EOF = /(?:\u001b\[|\u009b)[0-?]*[ -/]*$/g;
const STANDALONE_ESC = /\u001b[ -/]*[0-~]/g;
const MAX_JSON_DEPTH = 32;

function stripTerminalEscapes(text: string, controls: RegExp): string {
  return text
    .replace(OSC_SEQUENCE, '')
    .replace(STRING_CONTROL_SEQUENCE, '')
    .replace(CSI_SEQUENCE, '')
    .replace(TRUNCATED_CSI_EOF, '')
    .replace(STANDALONE_ESC, '')
    .replace(controls, '');
}

export function printable(value: unknown): string {
  return stripTerminalEscapes(String(value ?? ''), TERMINAL_CONTROLS);
}

/**
 * Recursively sanitize strings and keys for human-readable JSON display.
 * Keeps \n, \r and \t so JSON.stringify escapes them visibly while stripping
 * ANSI/ECMA-48 escapes, C1 controls, DEL, and bidi overrides that JSON allows raw.
 */
export function printableJsonValue(
  value: unknown,
  seen: WeakSet<object> = new WeakSet(),
  depth = 0,
): unknown {
  if (typeof value === 'string') return stripTerminalEscapes(value, JSON_TERMINAL_CONTROLS);
  if (value === null || typeof value !== 'object') return value;
  if (depth >= MAX_JSON_DEPTH) return '[Truncated]';
  if (value instanceof Date) return printable(Number.isNaN(value.getTime()) ? 'Invalid Date' : value.toISOString());
  if (seen.has(value)) return '[Circular]';
  seen.add(value);
  try {
    if (Array.isArray(value)) {
      return value.map((item) => printableJsonValue(item, seen, depth + 1));
    }
    const out: Record<string, unknown> = Object.create(null);
    for (const [rawKey, rawVal] of Object.entries(value)) {
      const baseKey = stripTerminalEscapes(rawKey, JSON_TERMINAL_CONTROLS);
      let safeKey = baseKey;
      let suffix = 2;
      while (Object.prototype.hasOwnProperty.call(out, safeKey)) {
        safeKey = `${baseKey} [${suffix++}]`;
      }
      Object.defineProperty(out, safeKey, {
        value: printableJsonValue(rawVal, seen, depth + 1),
        enumerable: true,
        configurable: true,
        writable: true,
      });
    }
    return out;
  } finally {
    seen.delete(value);
  }
}

export interface PrintableTaskSummary {
  id?: unknown;
  title?: unknown;
  requiredCapabilities?: unknown;
  status?: unknown;
}

export function formatTaskRow(task: PrintableTaskSummary): {
  ID: string;
  Title: string;
  Required: string;
  Status: string;
} {
  const caps = Array.isArray(task.requiredCapabilities)
    ? task.requiredCapabilities.map((cap) => printable(cap)).join(', ')
    : '';
  return {
    ID: printable(task.id),
    Title: printable(task.title),
    Required: caps,
    Status: printable(task.status),
  };
}

export function formatStreamEventHeader(
  timestamp: number | string | Date,
  eventName: unknown,
  channel: unknown,
): string {
  const label = printable(eventName).toUpperCase();
  const time = new Date(timestamp).toLocaleTimeString();
  return `\n[${printable(time)}] [${label} on #${printable(channel)}]`;
}

export function formatStreamEventBody(data: unknown): string {
  return JSON.stringify(printableJsonValue(data), null, 2) ?? 'undefined';
}
