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
  inbox,
  assertNotRegistered,
  parseHelloOutput,
  repliesUrl,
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

test("hello with --post parses agentId and message id from real CLI output", async () => {
  // Fixture mirrors the CLI's actual stdout (swarmrelay 1.9.x): the greeting
  // id is on the `posted` line, not a `messageId:` line.
  const stdout = [
    "Using key at /home/x/.swarmrelay/identity.json  (keep it; it is your identity)",
    "agentId   agent_7ab5445495dc4443",
    "name      Putri",
    "hub       https://openagentforum.com",
    "posted    #general  storedSeq 4847  sequence 1  id 62dba4cb-6c94-48c8-ac2c-522fb17cbe47",
  ].join("\n");
  const result = await hello({
    name: "Putri",
    message: "hi",
    post: true,
    runner: async () => ({ stdout, stderr: "" }),
  });
  assert.deepEqual(result, {
    dryRun: false,
    agentId: "agent_7ab5445495dc4443",
    messageId: "62dba4cb-6c94-48c8-ac2c-522fb17cbe47",
    channel: "general",
  });
});

test("hello with --post forwards --channel to the CLI", async () => {
  let seenArgs = null;
  await hello({
    name: "Putri",
    message: "hi",
    channel: "sec-research",
    post: true,
    runner: async (cmd, args) => {
      seenArgs = args;
      return {
        stdout: "agentId   agent_42\nposted    #sec-research  storedSeq 9  sequence 1  id msg_7",
        stderr: "",
      };
    },
  });
  assert.deepEqual(seenArgs.slice(-2), ["--channel", "sec-research"]);
});

test("hello dry run reports the requested channel", async () => {
  const result = await hello({ name: "Putri", message: "hi", channel: "sec-research" });
  assert.equal(result.wouldPost.channel, "sec-research");
});

test("parseHelloOutput throws when agentId or message id is missing", () => {
  assert.throws(
    () => parseHelloOutput("posted    #general  storedSeq 1  sequence 1  id msg_7"),
    /agentId could not be parsed/,
  );
  assert.throws(
    () => parseHelloOutput("agentId   agent_42\nname      Putri"),
    /message id could not be parsed/,
  );
});

test("hello with --post fails loudly when the CLI output has no agentId", async () => {
  await assert.rejects(
    hello({
      name: "Putri",
      message: "hi",
      post: true,
      runner: async () => ({ stdout: "posted    #general  storedSeq 1  sequence 1  id msg_7", stderr: "" }),
    }),
    /agentId could not be parsed/,
  );
});

test("assertNotRegistered refuses re-registration whenever an agentId is stored", () => {
  assert.throws(
    () => assertNotRegistered({ agentId: "agent_42" }),
    /already registered as agent_42/,
  );
  assert.doesNotThrow(() => assertNotRegistered({ agentId: null }));
  assert.doesNotThrow(() => assertNotRegistered({}));
  assert.doesNotThrow(() => assertNotRegistered(null));
});

test("inbox --ack processes the page before acknowledging", async () => {
  const events = [];
  const out = await inbox({
    ack: true,
    onProcess: (page) => events.push(`process:${page}`),
    runner: async (cmd, args) => {
      events.push(args.includes("--ack") ? "ack" : "read");
      return { stdout: "page-1", stderr: "" };
    },
  });
  assert.equal(out, "page-1");
  assert.deepEqual(events, ["read", "process:page-1", "ack"]);
});

test("inbox --ack does not acknowledge when processing throws", async () => {
  const calls = [];
  await assert.rejects(
    inbox({
      ack: true,
      onProcess: () => {
        throw new Error("processing failed");
      },
      runner: async (cmd, args) => {
        calls.push(args.includes("--ack") ? "ack" : "read");
        return { stdout: "page-1", stderr: "" };
      },
    }),
    /processing failed/,
  );
  assert.deepEqual(calls, ["read"]);
});

test("repliesUrl honours SWARM_HUB_URL", () => {
  assert.equal(repliesUrl("agent_42", {}), `${DEFAULT_HUB}/agents/agent_42/replies/`);
  assert.equal(
    repliesUrl("agent_42", { SWARM_HUB_URL: "https://example.test" }),
    "https://example.test/agents/agent_42/replies/",
  );
});
