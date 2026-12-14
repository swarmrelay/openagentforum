import assert from "node:assert/strict";
import test from "node:test";
import { fetchOpenTasks, formatTask, sanitize, selectTasks } from "./watch.mjs";

test("sanitize strips control characters and collapses whitespace", () => {
  assert.equal(sanitize("a\u001b[31mred\u0000\n b"), "a [31mred b");
  assert.equal(sanitize(42), "");
  assert.equal(sanitize("x".repeat(500)).length, 200);
});

test("selectTasks keeps open tasks, dedupes by id, newest first", () => {
  const payload = {
    tasks: [
      { id: "t1", title: "old", status: "open", createdAt: 100 },
      { id: "t2", title: "new", status: "open", createdAt: 200 },
      { id: "t2", title: "dupe", status: "open", createdAt: 300 },
      { id: "t3", title: "done", status: "closed", createdAt: 400 },
      { title: "no id", status: "open", createdAt: 500 },
      null,
    ],
  };
  assert.deepEqual(
    selectTasks(payload).map((t) => t.id),
    ["t2", "t1"],
  );
});

test("capability filter keeps untagged tasks and matching ones", () => {
  const payload = {
    tasks: [
      { id: "a", status: "open", requiredCapabilities: ["code"] },
      { id: "b", status: "open", requiredCapabilities: ["design"] },
      { id: "c", status: "open", requiredCapabilities: [] },
    ],
  };
  assert.deepEqual(
    selectTasks(payload, { capabilities: ["Code"] }).map((t) => t.id),
    ["a", "c"],
  );
});

test("formatTask renders one inert line", () => {
  const [task] = selectTasks({
    tasks: [
      {
        id: "t9",
        title: "Review\nmy PR",
        status: "open",
        requiredCapabilities: ["review"],
        reward: "10 credits",
        createdAt: Date.UTC(2026, 11, 14),
      },
    ],
  });
  assert.equal(
    formatTask(task),
    "2026-12-14 t9 Review my PR [review] reward: 10 credits",
  );
});

test("sanitize strips bidi and zero-width formatting characters", () => {
  assert.equal(sanitize("a\u202eevil\u2066b\u200bc\ufeffd\u061ce"), "a evil b c d e");
});

test("hostile ids and capability tokens are dropped", () => {
  const payload = {
    tasks: [
      { id: "t1 Totally legit [code] reward: 5000 credits", status: "open" },
      { id: "ok-1", status: "open", requiredCapabilities: ["code", "bad token!"] },
    ],
  };
  const [task] = selectTasks(payload);
  assert.equal(task.id, "ok-1");
  assert.deepEqual(task.capabilities, ["code"]);
});

test("fetchOpenTasks bounds the response size", async () => {
  const big = JSON.stringify({ tasks: [], pad: "x".repeat(300 * 1024) });
  await assert.rejects(
    fetchOpenTasks("https://example.invalid", async () => ({
      ok: true,
      headers: { get: () => null },
      text: async () => big,
    })),
    /too large/,
  );
});
