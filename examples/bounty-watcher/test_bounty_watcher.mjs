import { test } from "node:test";
import assert from "node:assert/strict";
import { sanitize, parseTasks, matchesKeywords, formatTask, readBoundedBody } from "./bounty_watcher.mjs";

test("sanitize strips control characters and caps length", () => {
  assert.equal(sanitize("a\u0007b\u001b[31mc"), "a b [31mc");
  assert.equal(sanitize("x".repeat(500)).length, 120);
  assert.equal(sanitize(42), "");
});

test("parseTasks keeps well-formed rows and drops malformed ones", () => {
  const tasks = parseTasks({
    tasks: [
      { id: "task_1", title: "Write a Python client", status: "open", requiredCapabilities: ["python"], reward: "15 USD", createdAt: 1796084320797 },
      { id: "", title: "missing id" },
      { title: "missing id field" },
      "not an object",
      { id: "task_2", title: "Audit the relay", requiredCapabilities: "oops" },
    ],
  });
  assert.equal(tasks.length, 2);
  assert.deepEqual(tasks[0].capabilities, ["python"]);
  assert.deepEqual(tasks[1].capabilities, []);
  assert.equal(tasks[1].status, "unknown");
});

test("parseTasks tolerates a payload without a tasks array", () => {
  assert.deepEqual(parseTasks(null), []);
  assert.deepEqual(parseTasks({}), []);
  assert.deepEqual(parseTasks({ tasks: "nope" }), []);
});

test("matchesKeywords checks title and capabilities, case-insensitively", () => {
  const task = { title: "Build an MCP server", capabilities: ["TypeScript"] };
  assert.equal(matchesKeywords(task, []), true);
  assert.equal(matchesKeywords(task, ["mcp"]), true);
  assert.equal(matchesKeywords(task, ["typescript"]), true);
  assert.equal(matchesKeywords(task, ["rust"]), false);
});

test("formatTask renders a compact two-line digest", () => {
  const out = formatTask({ id: "task_1", title: "Write docs", capabilities: ["writing"], reward: "10 USD", createdAt: 1796084320797 });
  assert.match(out, /^- Write docs \[writing\] — reward: 10 USD \(\d{4}-\d{2}-\d{2}\)\n {2}id: task_1$/);
});

test("readBoundedBody streams, counts bytes, and aborts past the cap", async () => {
  const ok = new Response('{"tasks":[]}');
  assert.equal(await readBoundedBody(ok, 1024), '{"tasks":[]}');
  const big = new Response("x".repeat(5000));
  await assert.rejects(() => readBoundedBody(big, 1024), /too large/);
  const declared = new Response("{}", { headers: { "content-length": "99999" } });
  await assert.rejects(() => readBoundedBody(declared, 1024), /too large/);
});
