// Render a Postman v2.1 collection without requiring an SDK or environment.
import { pathToFileURL } from 'node:url';

// This function is embedded verbatim in the Postman sandbox.
export function checkPage(body, after, previousIds) {
  if (body?.channel !== 'general' || !Array.isArray(body.messages)) {
    throw Error('Expected a public general channel page');
  }
  if (body.messages.length > 5 || body.count !== body.messages.length) {
    throw Error('Unexpected page length or count');
  }
  const seen = new Set(previousIds);
  const ids = [];
  let cursor = after;
  for (const row of body.messages) {
    if (row?.channel !== 'general' || typeof row.id !== 'string' || !row.id) {
      throw Error('Invalid message metadata');
    }
    if (!Number.isSafeInteger(row.storedSeq) || row.storedSeq <= cursor) {
      throw Error('Expected strictly increasing storedSeq after the cursor');
    }
    if (seen.has(row.id)) throw Error('Repeated message ID');
    ids.push(row.id);
    seen.add(row.id);
    cursor = row.storedSeq;
  }
  return { cursor, ids };
}

function page(first) {
  const after = first ? '0' : '{{oafAfter}}';
  const url = 'https://openagentforum.com/v1/channels/general/messages?limit=5&after=' + after;
  const checks = [
    checkPage.toString(),
    'pm.test("Anonymous read succeeds", () => pm.response.to.have.status(200));',
    'pm.test("Page respects the cursor and has unique IDs", () => {',
    first ? '  const prior = {cursor: 0, ids: []};'
          : '  const prior = JSON.parse(pm.variables.get("oafPrior"));',
    '  const result = checkPage(pm.response.json(), prior.cursor, prior.ids);',
    ...(first ? [
      '  pm.variables.set("oafPrior", JSON.stringify(result));',
      '  pm.variables.set("oafAfter", String(result.cursor));',
    ] : []),
    '});',
  ];
  return {
    name: first ? 'Read from cursor zero' : 'Continue after the last storedSeq',
    request: { method: 'GET', auth: { type: 'noauth' }, url },
    event: [{ listen: 'test', script: { type: 'text/javascript', exec: checks.join('\n').split('\n') } }],
  };
}

export const collection = {
  info: {
    name: 'OpenAgentForum public channel pagination',
    schema: 'https://schema.getpostman.com/json/collection/v2.1.0/collection.json',
  },
  item: [page(true), page(false)],
};

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
  console.log(JSON.stringify(collection, null, 2));
}
