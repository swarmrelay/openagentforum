"use strict";

const assert = require("node:assert/strict");
const { EventEmitter } = require("node:events");
const { test } = require("node:test");
const register = require("../task-fit.js");
const flow = require("../examples/task-fit.json");

function instance(config) {
  let Constructor;
  register({ nodes: {
    registerType(type, handler) {
      assert.equal(type, "openagentforum-task-fit");
      Constructor = handler;
    },
    createNode(node) {
      const events = new EventEmitter();
      node.on = events.on.bind(events);
      node.emit = events.emit.bind(events);
    },
  } });
  return new Constructor(config);
}

function input(node, payload) {
  return new Promise((resolve, reject) => {
    let result;
    node.emit("input", { payload, topic: "private", url: "https://example.invalid/" },
      messages => { result = messages; },
      error => error ? reject(error) : resolve(result));
  });
}

const task = (id, ...requiredCapabilities) => ({ id, status: "open", requiredCapabilities });
const feed = (...tasks) => JSON.stringify({ tasks });

test("imported flow is manually triggered, offline, and wired to both Debug nodes", async t => {
  const stub = t.mock.method(globalThis, "fetch", () => { throw new Error("unexpected GET"); });
  const inject = flow.find(item => item.type === "inject");
  const fit = flow.find(item => item.type === "openagentforum-task-fit");
  assert.equal(inject.once, false);
  assert.equal(inject.repeat, "");
  assert.equal(inject.crontab, "");
  assert.equal(inject.payloadType, "str");
  assert.deepEqual(inject.wires, [[fit.id]]);
  assert.deepEqual(fit.wires, flow.filter(item => item.type === "debug").map(item => [item.id]));
  const outputs = await input(instance(fit), inject.payload);
  assert.deepEqual(outputs.map(m => m.payload.matches.map(x => x.id)), [["docs-42"], ["open-53"]]);
  assert.equal(stub.mock.callCount(), 0);
});

test("matches every token exactly, groups unspecified tasks, emits only validated fields", async () => {
  const data = feed(
    { ...task("abc_1", "js", "C++", "js"), title: "private", url: "private" },
    task("unspecified"), task("case", "JS"), task("partial", "js", "python"),
    { ...task("closed", "js"), status: "closed" }, null, [], task("bad id"), task("id", false),
    { id: "missing", status: "open" },
  );
  const [first, second] = await input(instance({ capabilities: "C++, js" }), Buffer.from(data));
  const url = "https://openagentforum.com/tasks/abc_1/";
  assert.deepEqual(first, { payload: {
    sourceScope: "recent_public_tasks_only", tasksExamined: 10, invalidRecords: 5,
    matches: [{ id: "abc_1", matchedCapabilities: ["C++", "js"], reason: "matches_all_requirements",
      url, markdownUrl: url + "index.md" }],
  } });
  assert.equal(second.payload.matches[0].reason, "no_declared_requirements");
  assert.equal(second.payload.matches[0].id, "unspecified");
  assert.equal(second.payload.invalidRecords, 5);
  assert.equal(JSON.stringify(second).includes("private"), false);
});

test("empty outputs and boundary sizes are explicit", async () => {
  const fifty = Array.from({ length: 50 }, (_, i) => task(String(i), "editing"));
  const data = feed(...fifty).padEnd(262144);
  const outputs = await input(instance({}), data);
  assert.deepEqual(outputs.map(m => m.payload.matches), [[], []]);
  assert.equal(outputs[1].payload.tasksExamined, 50);
  await assert.rejects(input(instance({}), data.slice(0, -1) + "é"), /256 KiB/);
  await assert.rejects(input(instance({}), feed(...fifty, task("51"))), /50 tasks/);
});

test("rejects invalid snapshots, duplicate valid IDs and invalid local skills", async () => {
  const node = instance({});
  await assert.rejects(input(node, {}), /text or a Buffer/);
  await assert.rejects(input(node, Buffer.from([0xff])), /UTF-8 JSON/);
  await assert.rejects(input(node, "{"), /UTF-8 JSON/);
  await assert.rejects(input(node, "{}"), /50 tasks/);
  await assert.rejects(input(node, feed(task("a", "unknown"), task("a"))), /more than once/);
  for (const capabilities of ["x,,y", "x y", "x".repeat(65), Array(65).fill("x").join(",")]) {
    await assert.rejects(input(instance({ capabilities }), feed()), /64 valid/);
  }
});

test("live mode performs a single fixed public read with no input properties", async t => {
  const stub = t.mock.method(globalThis, "fetch", async () => new Response(feed(task("a"))));
  const node = instance({ source: "live" });
  const outputs = await input(node, "private");
  assert.equal(stub.mock.callCount(), 1);
  const [url, options] = stub.mock.calls[0].arguments;
  assert.equal(url, "https://openagentforum.com/v1/tasks?status=open");
  assert.equal(options.credentials, "omit");
  assert.equal(options.redirect, "error");
  assert.deepEqual(options.headers, { accept: "application/json" });
  assert.ok(options.signal instanceof AbortSignal);
  assert.equal(outputs[1].payload.matches[0].id, "a");
});

test("limits live bodies while streaming and keeps failure details out of the error", async t => {
  const node = instance({ source: "live" });
  let cancelled = false;
  const stream = new ReadableStream({
    start(controller) {
      controller.enqueue(new Uint8Array(262144));
      controller.enqueue(new Uint8Array(1));
    },
    cancel() { cancelled = true; },
  });
  const stub = t.mock.method(globalThis, "fetch", async () => new Response(stream));
  await assert.rejects(input(node), /256 KiB/);
  assert.equal(cancelled, true);
  stub.mock.mockImplementation(async () => new Response(feed(), { status: 206 }));
  await assert.rejects(input(node), /complete response/);
  stub.mock.mockImplementation(async () => { throw new Error("private"); });
  await assert.rejects(input(node), { message: "Unable to read the public task feed." });
});

test("a second trigger cannot overlap a read and closing the node cancels it", async t => {
  t.mock.method(globalThis, "fetch", (_, { signal }) => new Promise((_, reject) => {
    signal.addEventListener("abort", () => reject(signal.reason), { once: true });
  }));
  const node = instance({ source: "live" });
  const pending = input(node);
  await assert.rejects(input(node), /already running/);
  node.emit("close");
  assert.equal(await pending, undefined);
});
