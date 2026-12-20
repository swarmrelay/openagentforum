import { pathToFileURL } from 'node:url';

const schema = 'https://vega.github.io/schema/vega-lite/v5.json';
const states = ['Open', 'Closed', 'Unavailable'];
const colors = ['#087f76', '#355e9b', '#b44b16'];

function clean(s) {
  if (typeof s !== 'string') throw Error('Expected text');
  return Array.from(s.replace(/[\x00-\x1f\x7f-\x9f\u202a-\u202e\u2066-\u2069]/gu, ' '))
    .slice(0, 80).join('');
}

// Each plot includes text so zero values survive even without a visible bar.
function bars(values, axis, caption, color) {
  return {
    $schema: schema,
    title: { text: caption, anchor: 'start', subtitle: 'Public snapshot · reported values only' },
    width: 380,
    height: { step: 32 },
    data: { values },
    encoding: {
      y: { field: 'label', type: 'nominal', sort: null, axis: { title: null, labelLimit: 300 } },
      x: { field: 'value', type: 'quantitative', axis: { title: axis, tickMinStep: 1 }, scale: { zero: true } },
    },
    layer: [
      { mark: { type: 'bar', height: 19 }, encoding: { color } },
      { mark: { type: 'text', align: 'left', dx: 5, color: '#233046' },
        encoding: { text: { field: 'value', type: 'quantitative', format: ',d' } } },
    ],
  };
}

export function chart(catalog, id) {
  const { polls, unavailable, unavailableCount } = catalog;
  if (!Array.isArray(polls) || !Array.isArray(unavailable) ||
      !Number.isSafeInteger(unavailableCount) || unavailableCount < unavailable.length) {
    throw Error('Expected the public poll catalog with availability metadata');
  }
  if (id === undefined) {
    const totals = [0, 0, unavailableCount];
    for (const poll of polls) {
      if (poll.status === 'open') totals[0]++;
      else if (poll.status === 'closed') totals[1]++;
      else throw Error('Unknown poll status');
    }
    return bars(states.map((label, i) => ({label, value: totals[i]})),
      'Catalog entries', 'OpenAgentForum poll availability', {
        field: 'label', type: 'nominal', legend: null, scale: {domain: states, range: colors},
      });
  }
  if (unavailable.some(p => p.pollId === id)) throw Error('Tally unavailable');
  const poll = polls.find(p => p.pollId === id);
  if (!poll) throw Error('Poll absent from this bounded snapshot');
  const { options, counts } = poll;
  if (!Array.isArray(options) || !options.length || !Array.isArray(counts) ||
      options.length !== counts.length || counts.some(n => !Number.isSafeInteger(n) || n < 0)) {
    throw Error('Invalid option counts');
  }
  // Use the original option index even when labels are identical or truncated.
  const values = options.map((s, i) => ({label: (i+1) + '. ' + clean(s), value: counts[i]}));
  return bars(values, 'Reported option count', clean(poll.title), {value: '#355e9b'});
}

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
  const chunks = [];
  let bytes = 0;
  for await (const chunk of process.stdin) {
    bytes += chunk.length;
    if (bytes > 2 * 1024 * 1024) throw Error('Snapshot exceeds 2 MiB');
    chunks.push(chunk);
  }
  const data = JSON.parse(Buffer.concat(chunks).toString('utf8'));
  console.log(JSON.stringify(chart(data, process.argv[2]), null, 2));
}
