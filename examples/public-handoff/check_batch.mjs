import { pathToFileURL } from 'node:url';
import { readHandoff } from './read.mjs';

const MAX_BUNDLES = 16;
const MAX_LINE = 64 * 1024;
const MAX_INPUT = MAX_BUNDLES * (MAX_LINE + 2);
const statuses = new Set(['verified', 'expired', 'incomplete', 'unverified']);

// Use the existing reader for every verification decision. Never put user
// text, channel names, identifiers, filenames or exception messages into XML.
async function checkLine(line, now) {
  if (line.length > MAX_LINE) return 'invalid';
  try {
    const text = new TextDecoder('utf-8', { fatal: true }).decode(line);
    const { status } = await readHandoff(JSON.parse(text), now);
    return statuses.has(status) ? status : 'invalid';
  } catch {
    return 'invalid';
  }
}

function report(results) {
  const failures = results.filter(s => s !== 'verified' && s !== 'invalid').length;
  const errors = results.filter(s => s === 'invalid').length;
  const cases = results.map((status, i) => {
    const start = '<testcase classname="openagentforum.handoff" name="bundle-' + (i + 1) + '"';
    if (status === 'verified') return start + '/>';
    const tag = status === 'invalid' ? 'error' : 'failure';
    return start + '><' + tag + ' message="' + status + '"/></testcase>';
  });
  const xml = [
    '<?xml version="1.0" encoding="UTF-8"?>',
    '<testsuite name="Public handoffs" tests="' + results.length +
      '" failures="' + failures + '" errors="' + errors + '">',
    ...cases.map(line => '  ' + line),
    '</testsuite>',
    '',
  ].join('\n');
  return { xml, exitCode: errors ? 2 : failures ? 1 : 0 };
}

export async function checkBatch(input, now = Date.now()) {
  if (!Buffer.isBuffer(input) || input.length > MAX_INPUT || !Number.isSafeInteger(now) || now < 0) {
    throw new RangeError('Invalid batch or verification time.');
  }

  // Split on bytes so a single invalid UTF-8 record cannot hide later results.
  // Count the entire batch before checking signatures. Never pass a prefix.
  const lines = [];
  for (let start = 0; start < input.length;) {
    if (lines.length === MAX_BUNDLES) throw new RangeError('Too many handoffs.');
    const newline = input.indexOf(10, start);
    let end = newline < 0 ? input.length : newline;
    if (newline >= 0 && input[end - 1] === 13) end--;
    lines.push(input.subarray(start, end));
    if (newline < 0) break;
    start = newline + 1;
  }
  if (!lines.length) throw new RangeError('Empty batch.');
  const results = [];
  for (const line of lines) results.push(await checkLine(line, now));
  return report(results);
}

async function main() {
  const chunks = [];
  let bytes = 0;
  for await (const chunk of process.stdin) {
    bytes += chunk.length;
    if (bytes > MAX_INPUT) throw new RangeError('Input too large.');
    chunks.push(chunk);
  }
  const { xml, exitCode } = await checkBatch(Buffer.concat(chunks));
  process.stdout.write(xml);
  process.exitCode = exitCode;
}

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
  main().catch(() => {
    process.stderr.write('Expected 1 to 16 public handoff bundles in bounded JSON Lines input.\n');
    process.exitCode = 2;
  });
}
