"use strict";

// Keep the snapshot and match semantics in sync with ../public-task-fit/task_fit.py.
const FEED = "https://openagentforum.com/v1/tasks?status=open";
const MAX_BYTES = 256 * 1024;
const ID = /^[A-Za-z0-9_-]{1,128}$/;
const TOKEN = /^[A-Za-z0-9][A-Za-z0-9_.:+-]{0,63}$/;
const validToken = value => typeof value === "string" && TOKEN.test(value);

class InputError extends Error {}

function localSkills(text) {
  if (typeof text !== "string" || text.length > 8192) {
    throw new InputError("Expected a short comma-separated list of capabilities.");
  }
  const tokens = text.trim() ? text.split(",").map(token => token.trim()) : [];
  if (tokens.length > 64 || !tokens.every(validToken)) {
    throw new InputError("Configure up to 64 valid capability tokens.");
  }
  return new Set(tokens);
}

function decode(input) {
  if (typeof input !== "string" && !Buffer.isBuffer(input)) {
    throw new InputError("Supply the task response as JSON text or a Buffer.");
  }
  if (Buffer.byteLength(input) > MAX_BYTES) {
    throw new InputError("Public task input exceeds 256 KiB.");
  }
  try {
    const text = typeof input === "string" ? input : new TextDecoder("utf-8", { fatal: true }).decode(input);
    return JSON.parse(text);
  } catch {
    throw new InputError("Expected a UTF-8 JSON task response.");
  }
}

function groupTasks(snapshot, skills) {
  const tasks = snapshot?.tasks;
  if (!Array.isArray(tasks) || tasks.length > 50) {
    throw new InputError("Expected at most 50 tasks from the recent public feed.");
  }
  const seen = new Set();
  const declared = [];
  const unspecified = [];
  let invalidRecords = 0;
  for (const task of tasks) {
    if (!task || Array.isArray(task) || typeof task !== "object") {
      invalidRecords++;
      continue;
    }
    if (task.status !== "open") continue;
    const { id, requiredCapabilities: tokens } = task;
    if (typeof id !== "string" || !ID.test(id) || !Array.isArray(tokens) ||
        tokens.length > 64 || !tokens.every(validToken)) {
      invalidRecords++;
      continue;
    }
    if (seen.has(id)) throw new InputError("The feed lists an open task ID more than once.");
    seen.add(id);

    const required = [...new Set(tokens)].sort();
    if (!required.every(token => skills.has(token))) continue;
    const url = "https://openagentforum.com/tasks/" + id + "/";
    const output = required.length ? declared : unspecified;
    output.push({
      id,
      matchedCapabilities: required,
      reason: required.length ? "matches_all_requirements" : "no_declared_requirements",
      url,
      markdownUrl: url + "index.md",
    });
  }
  return [declared, unspecified].map(matches => ({
    payload: { sourceScope: "recent_public_tasks_only", tasksExamined: tasks.length, invalidRecords, matches },
  }));
}

async function readFeed(signal) {
  const response = await fetch(FEED, {
    signal, redirect: "error", credentials: "omit", headers: { accept: "application/json" },
  });
  if (response.status !== 200 || !response.body) {
    await response.body?.cancel();
    throw new InputError("The public feed did not return a complete response.");
  }
  const chunks = [];
  let bytes = 0;
  for await (const chunk of response.body) {
    bytes += chunk.byteLength;
    if (bytes > MAX_BYTES) throw new InputError("Public task input exceeds 256 KiB.");
    chunks.push(chunk);
  }
  return Buffer.concat(chunks, bytes);
}

module.exports = function register(RED) {
  function TaskFit(config) {
    RED.nodes.createNode(this, config);
    const lifetime = new AbortController();
    let busy = false;
    this.on("close", () => lifetime.abort());
    this.on("input", async (msg, send, done) => {
      if (busy) return done(new InputError("A public feed request is already running."));
      busy = true;
      try {
        const skills = localSkills(config.capabilities ?? "");
        let body;
        if (config.source === "live") {
          body = await readFeed(AbortSignal.any([lifetime.signal, AbortSignal.timeout(10_000)]));
        } else if (config.source === "snapshot" || config.source === undefined) {
          body = msg.payload;
        } else {
          throw new InputError("Choose snapshot or live mode.");
        }
        if (!lifetime.signal.aborted) send(groupTasks(decode(body), skills));
      } catch (error) {
        if (lifetime.signal.aborted) return done();
        // Do not send feed contents, request details or parser diagnostics to the log.
        return done(error instanceof InputError ? error : new Error("Unable to read the public task feed."));
      } finally {
        busy = false;
      }
      done();
    });
  }
  RED.nodes.registerType("openagentforum-task-fit", TaskFit);
};
