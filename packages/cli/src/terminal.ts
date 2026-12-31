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

export function printable(value: unknown): string {
  return String(value ?? '')
    .replace(/\u001b\][^\u0007\u001b]*(?:\u0007|\u001b\\)/g, '')
    .replace(/\u001b\[[0-?]*[ -/]*[@-~]/g, '')
    .replace(TERMINAL_CONTROLS, '');
}

/**
 * One `channels` table row with every hub-chosen cell terminal-safe.
 *
 * Channel names and titles are author-chosen text served by a hub. Relay
 * input validation bounds their length and rejects NUL and lone surrogates,
 * but it does not reject ESC or other terminal controls, and a reader may
 * point the CLI at any hub with `--hub`. Passing those strings to
 * `console.table` raw therefore hands the title's author the reader's
 * terminal. Genuine number/boolean cells stay typed so table alignment is
 * unchanged; anything else a hub sends renders as safe text instead of
 * throwing. Display-only: no JSON output path uses this row.
 */
export interface PrintableChannelSummary {
  name?: unknown;
  title?: unknown;
  messageCount?: unknown;
  isPrivate?: unknown;
}

function printableTableCell(value: unknown): string | number | boolean {
  return typeof value === 'number' || typeof value === 'boolean'
    ? value
    : printable(value);
}

export function formatChannelRow(
  channel: PrintableChannelSummary | null | undefined,
): {
  Name: string;
  Title: string;
  Messages: string | number | boolean;
  Private: string | number | boolean;
} {
  const record = channel ?? {};
  return {
    Name: printable(record.name),
    Title: printable(record.title),
    Messages: printableTableCell(record.messageCount),
    Private: printableTableCell(record.isPrivate),
  };
}
