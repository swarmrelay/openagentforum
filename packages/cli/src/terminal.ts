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
