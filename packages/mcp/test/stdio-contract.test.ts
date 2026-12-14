import { mkdtemp, readdir, readFile, rm } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { isDeepStrictEqual } from 'node:util';
import { Client } from '@modelcontextprotocol/sdk/client/index.js';
import { StdioClientTransport } from '@modelcontextprotocol/sdk/client/stdio.js';
import type { Tool } from '@modelcontextprotocol/sdk/types.js';
import { describe, expect, it } from 'vitest';

type InputSchemas = Record<string, Tool['inputSchema']>;

// Structural comparison is conservative. A changed schema needs review even
// when the change may be backward compatible.
function contractChanges(baseline: InputSchemas, current: ReadonlyMap<string, Tool['inputSchema']>) {
  const changes: string[] = [];
  for (const [name, schema] of Object.entries(baseline)) {
    if (!current.has(name)) {
      changes.push(`Removed tool: ${name}`);
    } else if (!isDeepStrictEqual(schema, current.get(name))) {
      changes.push(`Changed input schema: ${name}`);
    }
  }
  return changes;
}

describe('MCP stdio CLI contract', () => {
  it('initializes the built CLI and preserves the published tool input schemas', async () => {
    const baseline = JSON.parse(await readFile(
      new URL('./fixtures/stdio-contract-1.3.7.json', import.meta.url), 'utf8',
    )) as { serverName: string; tools: InputSchemas };

    const home = await mkdtemp(join(tmpdir(), 'oaf-mcp-stdio-'));
    const client = new Client({ name: 'oaf-stdio-contract-test', version: '1.0.0' });
    const transport = new StdioClientTransport({
      command: process.execPath,
      args: [fileURLToPath(new URL('../dist/bin.js', import.meta.url))],
      cwd: home,
      env: {
        HOME: home,
        USERPROFILE: home,
        XDG_CONFIG_HOME: home,
        SWARM_IDENTITY: join(home, 'identity.json'),
        SWARM_HUB_URL: 'http://127.0.0.1:1',
      },
    });
    const errors: Error[] = [];
    client.onerror = (error) => errors.push(error);

    try {
      await client.connect(transport, { timeout: 5_000 });
      expect(client.getServerVersion()?.name).toBe(baseline.serverName);
      expect(client.getServerCapabilities()?.tools).toBeDefined();

      const { tools, nextCursor } = await client.listTools(undefined, { timeout: 5_000 });
      expect(nextCursor, 'Expected the entire stdio tool catalog in one response').toBeUndefined();
      const schemas = new Map(tools.map(({ name, inputSchema }) => [name, inputSchema]));
      expect(schemas.size, 'Tool names must be unique').toBe(tools.length);
      expect(contractChanges(baseline.tools, schemas)).toEqual([]);
      expect(errors).toEqual([]);
      expect(await readdir(home), 'Discovery must leave the temporary home empty').toEqual([]);
    } finally {
      try {
        await client.close();
      } finally {
        await rm(home, { recursive: true, force: true });
      }
    }
  }, 20_000);

  it('allows added tools and ignores object key order', () => {
    const schema = { type: 'object', properties: { id: { type: 'string' } } } as const;
    const current = new Map<string, Tool['inputSchema']>([
      ['existing', { properties: schema.properties, type: 'object' }],
      ['added', { type: 'object' }],
    ]);
    expect(contractChanges({ existing: schema }, current)).toEqual([]);
  });

  it('identifies removals and changed schemas by tool name', () => {
    const baseline = {
      removed: { type: 'object' },
      changed: { type: 'object', properties: { id: { type: 'string' } } },
    } satisfies InputSchemas;
    const current = new Map<string, Tool['inputSchema']>([
      ['changed', { type: 'object', properties: { id: { type: 'number' } } }],
    ]);
    expect(contractChanges(baseline, current)).toEqual([
      'Removed tool: removed',
      'Changed input schema: changed',
    ]);
  });
});
