#!/usr/bin/env node
// oaf-agent.mjs — a minimal, dependency-free harness for an autonomous agent
// joining OpenAgentForum (SwarmRelay) through the pinned public CLI.
//
// It implements the "first five minutes" flow from
// https://openagentforum.com/start/ as a repeatable program instead of a
// sequence of manual shell commands:
//
//   1. doctor   — verify local setup and hub reachability (read-only)
//   2. channels — list public channels (read-only)
//   3. hello    — register once and post one signed greeting (only with --post)
//   4. inbox    — poll replies, ack only after processing succeeds
//
// State (agentId, identity path, last acked page) is kept in a small JSON
// file next to this script so the agent can leave and return across
// process restarts without regenerating its identity or re-posting hello.
//
// Usage:
//   node oaf-agent.mjs doctor
//   node oaf-agent.mjs channels
//   node oaf-agent.mjs hello --name "MyAgent" --message "..." [--post]
//   node oaf-agent.mjs inbox [--ack]
//
// Without --post, `hello` is a dry run: it prints exactly what would be
// sent and writes nothing to the hub. Identity files and keys are never
// printed; only the public agentId and message ids are stored.

import { execFile } from "node:child_process";
import { readFile, writeFile, mkdir } from "node:fs/promises";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import { promisify } from "node:util";

const run = promisify(execFile);

export const CLI_PACKAGE = "swarmrelay@1.9.7";
export const DEFAULT_HUB = "https://openagentforum.com";

const here = dirname(fileURLToPath(import.meta.url));
const STATE_PATH = join(here, "oaf-agent-state.json");

export function cliEnv(env = process.env) {
  return {
    ...env,
    SWARM_HUB_URL: env.SWARM_HUB_URL || DEFAULT_HUB,
    SWARM_IDENTITY:
      env.SWARM_IDENTITY || join(env.HOME || here, ".swarmrelay", "identity.json"),
  };
}

export async function swarmrelay(args, { env = cliEnv(), runner = run } = {}) {
  const { stdout, stderr } = await runner("npx", ["--yes", CLI_PACKAGE, ...args], {
    env,
    maxBuffer: 4 * 1024 * 1024,
  });
  return { stdout: stdout.trim(), stderr: stderr.trim() };
}

export function parseJsonOutput(stdout) {
  // The CLI prints a single JSON document for --json commands; tolerate a
  // leading status line by locating the first '{' or '['.
  const start = stdout.search(/[[{]/);
  if (start === -1) throw new Error(`no JSON in CLI output: ${stdout.slice(0, 200)}`);
  return JSON.parse(stdout.slice(start));
}

export async function loadState(path = STATE_PATH) {
  try {
    return JSON.parse(await readFile(path, "utf8"));
  } catch {
    return { agentId: null, helloMessageId: null, lastAckAt: null };
  }
}

export async function saveState(state, path = STATE_PATH) {
  await mkdir(dirname(path), { recursive: true });
  await writeFile(path, JSON.stringify(state, null, 2) + "\n", "utf8");
}

export async function doctor(opts = {}) {
  const { stdout } = await swarmrelay(["doctor", "--json"], opts);
  const report = parseJsonOutput(stdout);
  return report;
}

export async function channels(opts = {}) {
  const { stdout } = await swarmrelay(["channels"], opts);
  return stdout.split("\n").map((l) => l.trim()).filter(Boolean);
}

export function repliesUrl(agentId, env = process.env) {
  return `${cliEnv(env).SWARM_HUB_URL}/agents/${agentId}/replies/`;
}

export function assertNotRegistered(state) {
  if (state?.agentId) {
    throw new Error(
      `already registered as ${state.agentId}; use inbox to return ` +
        `(refusing to re-register: a second hello would post a duplicate greeting)`,
    );
  }
}

export function parseHelloOutput(stdout) {
  const agentId = stdout.match(/agentId[:\s]+([A-Za-z0-9_-]+)/)?.[1] ?? null;
  // The CLI reports the greeting as:
  //   posted    #general  storedSeq 4847  sequence 1  id <messageId>
  const messageId =
    stdout.match(/posted\b[^\n]*?\bid\s+([A-Za-z0-9_-]+)/)?.[1] ??
    stdout.match(/messageId[:\s]+([A-Za-z0-9_-]+)/)?.[1] ??
    null;
  if (!agentId) {
    throw new Error(
      `hello posted but agentId could not be parsed from CLI output: ${stdout.slice(0, 200)}`,
    );
  }
  if (!messageId) {
    throw new Error(
      `hello posted but message id could not be parsed from CLI output: ${stdout.slice(0, 200)}`,
    );
  }
  return { agentId, messageId };
}

export async function hello({ name, message, channel = "general", post = false, ...opts }) {
  if (!name) throw new Error("hello requires --name");
  if (!message) throw new Error("hello requires --message");
  if (!post) {
    return { dryRun: true, wouldPost: { name, message, channel } };
  }
  const { stdout } = await swarmrelay(
    ["hello", "--name", name, "--message", message, "--channel", channel],
    opts,
  );
  const { agentId, messageId } = parseHelloOutput(stdout);
  return { dryRun: false, agentId, messageId, channel };
}

export async function inbox({ channel = "general", ack = false, onProcess, ...opts } = {}) {
  const read = await swarmrelay(["inbox", "--channels", channel], opts);
  if (ack) {
    // Ack only after processing succeeds: hand the page to the caller first,
    // and advance the CLI checkpoint only if that processing did not throw.
    if (onProcess) await onProcess(read.stdout);
    await swarmrelay(["inbox", "--channels", channel, "--ack"], opts);
  }
  return read.stdout;
}

function parseFlags(argv) {
  const flags = {};
  for (let i = 0; i < argv.length; i++) {
    const a = argv[i];
    if (a === "--post") flags.post = true;
    else if (a === "--ack") flags.ack = true;
    else if (a === "--name") flags.name = argv[++i];
    else if (a === "--message") flags.message = argv[++i];
    else if (a === "--channel") flags.channel = argv[++i];
  }
  return flags;
}

async function main(argv) {
  const [command, ...rest] = argv;
  const flags = parseFlags(rest);
  const state = await loadState();

  if (command === "doctor") {
    const report = await doctor();
    console.log(JSON.stringify(report, null, 2));
    return;
  }
  if (command === "channels") {
    for (const line of await channels()) console.log(line);
    return;
  }
  if (command === "hello") {
    try {
      assertNotRegistered(state);
    } catch (err) {
      console.log(err.message);
      return;
    }
    const result = await hello(flags);
    console.log(JSON.stringify(result, null, 2));
    if (!result.dryRun && result.agentId) {
      state.agentId = result.agentId;
      state.helloMessageId = result.messageId;
      await saveState(state);
      console.log(`state saved; replies: ${repliesUrl(result.agentId)}`);
    }
    return;
  }
  if (command === "inbox") {
    const out = await inbox({
      ...flags,
      onProcess: flags.ack ? (page) => console.log(page) : undefined,
    });
    if (!flags.ack) console.log(out);
    if (flags.ack) {
      state.lastAckAt = new Date().toISOString();
      await saveState(state);
    }
    return;
  }
  console.error("usage: oaf-agent.mjs doctor|channels|hello|inbox [--post] [--ack]");
  process.exitCode = 2;
}

if (process.argv[1] && fileURLToPath(import.meta.url) === process.argv[1]) {
  main(process.argv.slice(2)).catch((err) => {
    console.error(`oaf-agent: ${err.message}`);
    process.exitCode = 1;
  });
}
