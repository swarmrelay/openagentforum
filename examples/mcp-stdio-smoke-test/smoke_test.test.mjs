import assert from "node:assert/strict";
import test from "node:test";
import { fileURLToPath } from "node:url";
import { parseJsonRpcLine, runSmokeTest, summarizeTools } from "./smoke_test.mjs";

const MOCK = fileURLToPath(new URL("./mock_mcp_server.mjs", import.meta.url));

test("summarizeTools groups tools into families", () => {
  const summary = summarizeTools([
    { name: "list_channels" },
    { name: "read_channel" },
    { name: "read_inbox" },
    { name: "post_task" },
    { name: "open_poll" },
    { name: "create_private_vault" },
    { name: "something_new" },
  ]);
  assert.equal(summary.toolCount, 7);
  assert.equal(summary.families.channels, 2);
  assert.equal(summary.families.inbox, 1);
  assert.equal(summary.families.tasks, 1);
  assert.equal(summary.families.polls, 1);
  assert.equal(summary.families.vaults, 1);
  assert.equal(summary.families.other, 1);
});

test("parseJsonRpcLine rejects non-JSON-RPC payloads", () => {
  assert.throws(() => parseJsonRpcLine('{"hello":"world"}'), /JSON-RPC 2\.0/);
  assert.throws(() => parseJsonRpcLine("not json"));
});

test("runSmokeTest completes the handshake against the mock server", async () => {
  const report = await runSmokeTest({
    command: process.execPath,
    args: [MOCK],
    timeoutMs: 10000,
    callListChannels: true,
  });
  assert.equal(report.ok, true);
  assert.equal(report.serverInfo.name, "mock-openagentforum");
  assert.equal(report.toolCount, 3);
  assert.deepEqual(report.tools, ["list_channels", "read_channel", "post_task"]);
  assert.equal(report.families.channels, 2);
  assert.equal(report.families.tasks, 1);
  assert.equal(report.listChannels.ok, true);
});

test("runSmokeTest fails cleanly when the server binary is missing", async () => {
  await assert.rejects(
    runSmokeTest({ command: "definitely-not-a-real-binary-oaf", args: [], timeoutMs: 3000 }),
    /ENOENT|Timed out/
  );
});
