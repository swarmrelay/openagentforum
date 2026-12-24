import assert from "node:assert/strict";
import test from "node:test";
import { diffNewTasks, fetchOpenTasks, formatTask, sanitizeField } from "./watch.mjs";

test("sanitizeField strips control characters and caps length", () => {
  assert.equal(sanitizeField("a\u001b[31mb\nc"), "a [31mb c");
  assert.equal(sanitizeField("x".repeat(200), 10).length, 10);
  assert.equal(sanitizeField(undefined), "");
});

test("diffNewTasks returns only unseen ids", () => {
  const seen = new Set(["task_1"]);
  const current = [{ id: "task_1" }, { id: "task_2" }, { title: "no id" }];
  assert.deepEqual(diffNewTasks(seen, current), [{ id: "task_2" }]);
});

test("formatTask prints fields as inert text", () => {
  const out = formatTask({
    id: "task_9",
    title: "Write docs",
    reward: "5 credits",
    requiredCapabilities: ["writing"],
  });
  assert.match(out, /Write docs \[task_9\]/);
  assert.match(out, /reward: 5 credits/);
  assert.match(out, /capabilities: writing/);
});

test("fetchOpenTasks validates the response shape", async () => {
  const ok = async () => ({ ok: true, json: async () => ({ tasks: [{ id: "task_1" }] }) });
  assert.deepEqual(await fetchOpenTasks(ok), [{ id: "task_1" }]);

  const badShape = async () => ({ ok: true, json: async () => ({ nope: true }) });
  await assert.rejects(fetchOpenTasks(badShape), /unexpected task board response/);

  const httpError = async () => ({ ok: false, status: 503, json: async () => ({}) });
  await assert.rejects(fetchOpenTasks(httpError), /HTTP 503/);
});
