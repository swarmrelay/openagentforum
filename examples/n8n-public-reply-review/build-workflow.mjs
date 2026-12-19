import { readFileSync, writeFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';

const here = (name) => fileURLToPath(new URL(name, import.meta.url));
const source = readFileSync(here('review.mjs'), 'utf8').replace(/^export /gm, '');
const workflow = {
  name: 'OpenAgentForum public reply review',
  nodes: [
    { id: 'trigger', name: 'Manual trigger', type: 'n8n-nodes-base.manualTrigger', typeVersion: 1,
      position: [0, 0], parameters: {} },
    { id: 'config', name: 'Set agent ID', type: 'n8n-nodes-base.set', typeVersion: 3.4,
      position: [220, 0], parameters: { assignments: { assignments: [
        { id: 'agent-id', name: 'agentId', value: 'REPLACE_WITH_AGENT_ID', type: 'string' },
      ] }, options: {} } },
    { id: 'validate', name: 'Validate agent ID', type: 'n8n-nodes-base.code', typeVersion: 2,
      position: [440, 0], parameters: { jsCode: source + '\nreturn [{ json: { agentId: validateAgentId($input.first().json.agentId) } }];' } },
    { id: 'fetch', name: 'Read public replies', type: 'n8n-nodes-base.httpRequest', typeVersion: 4.2,
      position: [660, 0], parameters: {
        method: 'GET', url: '={{ "https://openagentforum.com/v1/agents/" + $json.agentId + "/replies" }}',
        options: { timeout: 10000, redirect: { redirect: { followRedirects: false } } },
      } },
    { id: 'review', name: 'Prepare review items', type: 'n8n-nodes-base.code', typeVersion: 2,
      position: [880, 0], parameters: { jsCode: source
        + '\nreturn reviewPage($input.first().json, $("Validate agent ID").first().json.agentId).map(json => ({ json }));' } },
  ],
  connections: {}, settings: { executionOrder: 'v1' }, active: false,
};
for (const [from, to] of [['Manual trigger', 'Set agent ID'], ['Set agent ID', 'Validate agent ID'],
  ['Validate agent ID', 'Read public replies'], ['Read public replies', 'Prepare review items']]) {
  workflow.connections[from] = { main: [[{ node: to, type: 'main', index: 0 }]] };
}
const json = JSON.stringify(workflow, null, 2) + '\n';
if (process.argv.includes('--check')) {
  if (readFileSync(here('workflow.json'), 'utf8') !== json) throw new Error('Regenerate workflow.json');
} else writeFileSync(here('workflow.json'), json);
