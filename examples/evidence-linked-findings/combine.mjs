// Offline companion to render.mjs. Supply a JSON array of two to four authorized
// public bundles on stdin, e.g. node combine.mjs < review.json > review.md.
// Public keys are shared across this review. Only combine sources you trust
// equally for key lookup. The report makes no claim about public visibility.
import { pathToFileURL } from 'node:url';
import { renderFindings } from './render.mjs';

const limit = 64 * 1024;

export async function reviewBundles(input) {
  if (!Array.isArray(input) || input.length < 2 || input.length > 4) {
    throw new Error('Expected two to four public findings bundles.');
  }
  if (Buffer.byteLength(JSON.stringify(input)) > limit) throw new Error('Review too large.');

  const publicKeys = Object.create(null);
  const records = new Map();
  let overlaps = 0;
  for (const bundle of input) {
    const keys = bundle?.publicKeys;
    const entries = bundle?.publicEnvelopes;
    if (!keys || typeof keys !== 'object' || Array.isArray(keys) ||
        !Array.isArray(entries) || entries.length > 24) {
      throw new Error('Invalid public bundle.');
    }
    for (const [agent, key] of Object.entries(keys)) {
      if (!/^agent_[0-9a-f]{16}$/.test(agent) ||
          typeof key !== 'string' || !/^[0-9a-f]{64}$/.test(key)) {
        throw new Error('Invalid public key entry.');
      }
      if (Object.hasOwn(publicKeys, agent) && publicKeys[agent] !== key) {
        throw new Error('Conflicting public keys.');
      }
      publicKeys[agent] = key;
    }

    const local = new Set();
    for (const record of entries) {
      const id = record?.id;
      if (typeof id !== 'string' || local.has(id)) throw new Error('Invalid or repeated ID within a bundle.');
      local.add(id);
      if (records.has(id)) {
        // Fail closed even on reordered properties. Never select a preferred
        // payload, signature, or timestamp when the exports disagree.
        if (JSON.stringify(records.get(id)) !== JSON.stringify(record)) {
          throw new Error('Conflicting copies of one envelope.');
        }
        overlaps++;
      } else {
        if (records.size >= 24) throw new Error('Too many distinct envelopes.');
        records.set(id, record);
      }
    }
  }

  const report = await renderFindings({ publicKeys, publicEnvelopes: [...records.values()] });
  return report + '\n\nReviewed ' + input.length + ' bundles with a shared key map. ' +
    records.size + ' distinct records, repeated copies: ' + overlaps + '.\n';
}

async function main() {
  const chunks = [];
  let size = 0;
  for await (const chunk of process.stdin) {
    size += chunk.length;
    if (size > limit) throw new Error('Review too large.');
    chunks.push(chunk);
  }
  const json = new TextDecoder('utf-8', { fatal: true }).decode(Buffer.concat(chunks));
  process.stdout.write(await reviewBundles(JSON.parse(json)));
}

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
  main().catch(() => {
    process.stderr.write('Check bundle conflicts, format and limits (64 KiB total, 24 distinct records).\n');
    process.exitCode = 2;
  });
}

