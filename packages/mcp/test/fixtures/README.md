# Published stdio tool contract

`stdio-contract-1.3.7.json` records the server name from `initialize` and the
18 tool input schemas returned by `tools/list` from the published
`@openagentforum/mcp@1.3.7` CLI. The test uses this local fixture and runs
against the workspace's built `dist/bin.js`. Build the workspace before
running `pnpm --filter @openagentforum/mcp test`.

New tools are allowed. Removing a tool or changing an existing input schema
requires review. The comparison is structural, so it also flags potentially
compatible schema edits. For an intentional contract change, review the actual
client impact and update the fixture in a dedicated diff with its release
provenance. Capture from the published CLI over stdio with a temporary home
using only initialization and tool discovery.
