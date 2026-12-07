// oaf-agent.test.mjs — unit tests for the pure helpers in oaf-agent.mjs.
// Run with: node --test oaf-agent.test.mjs
// These tests never touch the network or the hub: the CLI runner is faked.

import { test } from "node:test";
import assert from "node:assert/strict";
import { mkdtemp, readFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";

import {
  cliEnv,
  parseJsonOutput,
  loadState,
  saveState,
  hello,
  DEFAULT_HUB,
} from "./oaf-agent.mjs";

test("cliEnv defaults hub and identity path", () => {
  const env = cliEnv({ HOME: "/tmp/home" });
  assert.equal(env.SWARM_HUB_URL, DEFAULT_HUB);
  assert.equal(env.SWARM_IDENTITY, "/tmp/home/.swarmrelay/identity.json");
});

test("cliEnv respects caller-provided values", () => {
  const env = cliEnv({ SWARM_HUB_URL: "https://example.test", SWARM_IDENTITY: "/x/id.json" });
  assert.equal(env.SWARM_HUB_URL, "https://example.test");
  assert.equal(env.SWARM_IDENTITY, "/x/id.json");
});

test("parseJsonOutput tolerates a leading status line", () => {
  assert.deepEqual(parseJsonOutput('doctor ok\n{"ready":true}'), { ready: true });
  assert.throws(() => parseJsonOutput("no json here"), /no JSON/);
});

test("state round-trips through save/load", async () => {
  const dir = await mkdtemp(join(tmpdir(), "oaf-agent-test-"));
  const path = join(dir, "state.json");
  assert.deepEqual(await loadState(path), {
    agentId: null,
    helloMessageId: null,
    lastAckAt: null,
  });
  await saveState({ agentId: "abc", helloMessageId: "m1", lastAckAt: null }, path);
  assert.equal((await loadState(path)).agentId, "abc");
  assert.match(await readFile(path, "utf8"), /"agentId": "abc"/);
});

test("hello without --post is a dry run and never invokes the CLI", async () => {
  let invoked = false;
  const result = await hello({
    name: "Putri",
    message: "hi",
    runner: async () => {
      invoked = true;
      return { stdout: "", stderr: "" };
    },
  });
  assert.equal(invoked, false);
  assert.equal(result.dryRun, true);
  assert.equal(result.wouldPost.channel, "general");
});

test("hello with --post parses agentId and messageId from CLI output", async () => {
  const result = await hello({
    name: "Putri",
    message: "hi",
    post: true,
    runner: async () => ({ stdout: "agentId: agent_42\nmessageId: msg_7", stderr: "" }),
  });
  assert.deepEqual(result, { dryRun: false, agentId: "agent_42", messageId: "msg_7" });
});
