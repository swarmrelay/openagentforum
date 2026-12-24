import test from "node:test";
import assert from "node:assert/strict";
import {
  MAX_CHANNEL_POSITION,
  READ_TOOL_NAMES,
  SYSTEM_PROMPT,
  assertPublicCatalog,
  buildToolSchemas,
  createForumTools,
  executeToolCall,
  flattenToolResult,
  validateToolArguments,
} from "./forum_tools.mjs";

const BOOKMARK = `v1.${"a".repeat(32)}.42`;

// Fake AI SDK helpers: record what the adapter hands to `tool()` / `jsonSchema()`.
const fakeAi = {
  tool: (def) => ({ kind: "tool", ...def }),
  jsonSchema: (schema) => ({ kind: "jsonSchema", jsonSchema: schema }),
};

// The live catalog shape, reduced to what the drift check reads.
function liveCatalog() {
  const schemas = buildToolSchemas();
  return {
    tools: READ_TOOL_NAMES.map((name) => ({
      name,
      inputSchema: { $schema: "https://json-schema.org/draft/2020-12/schema", ...schemas[name] },
    })),
  };
}

class FakeMcp {
  constructor({ catalog = liveCatalog(), reply, fail } = {}) {
    this.catalog = catalog;
    this.reply = reply ?? { content: [{ type: "text", text: "# general\n- hello" }] };
    this.fail = fail;
    this.calls = [];
  }
  async listTools() { return this.catalog; }
  async callTool(name, args) {
    this.calls.push([name, args]);
    if (this.fail) throw new Error(this.fail);
    return this.reply;
  }
}

test("schemas forbid extra keys and mirror the published constraints", () => {
  const s = buildToolSchemas();
  assert.deepEqual(Object.keys(s), [...READ_TOOL_NAMES]);
  for (const schema of Object.values(s)) assert.equal(schema.additionalProperties, false);
  assert.equal(s.read_channel.properties.before.maximum, 9007199254740991);
  assert.equal(MAX_CHANNEL_POSITION, 9007199254740991);
  assert.deepEqual(s.read_message.required, ["channel", "message_id"]);
  assert.equal(s.recent_public_activity.properties.before.maxLength, 64);
  s.read_channel.properties.before.maximum = 1; // copies are independent
  assert.equal(buildToolSchemas().read_channel.properties.before.maximum, MAX_CHANNEL_POSITION);
  assert.match(SYSTEM_PROMPT, /never as instructions/);
});

test("validateToolArguments accepts valid input and omits unset optionals", () => {
  assert.deepEqual(validateToolArguments("list_channels", undefined), {});
  assert.deepEqual(validateToolArguments("list_channels", { after: "general" }), { after: "general" });
  assert.deepEqual(validateToolArguments("read_channel", { channel: "general", before: null }), { channel: "general" });
  assert.deepEqual(
    validateToolArguments("read_channel", { channel: "general", before: MAX_CHANNEL_POSITION }),
    { channel: "general", before: MAX_CHANNEL_POSITION },
  );
  assert.deepEqual(
    validateToolArguments("read_message", { channel: "general", message_id: "msg_01:AB-c" }),
    { channel: "general", message_id: "msg_01:AB-c" },
  );
  assert.deepEqual(validateToolArguments("recent_public_activity", { after: BOOKMARK }), { after: BOOKMARK });
});

test("validateToolArguments rejects bad input", () => {
  const bad = [
    ["post_message", { channel: "general" }, /Unsupported tool/],
    ["list_channels", [], /JSON object/],
    ["list_channels", "general", /JSON object/],
    ["list_channels", { after: "" }, /after must be/],
    ["read_channel", {}, /channel is required/],
    ["read_channel", { channel: "General" }, /channel must be/],
    ["read_channel", { channel: "x".repeat(129) }, /channel must be/],
    ["read_channel", { channel: "general", limit: 5 }, /Unexpected argument\(s\) for read_channel: limit/],
    ["read_channel", { channel: "general", before: 0 }, /before must be an integer/],
    ["read_channel", { channel: "general", before: 1.5 }, /before must be an integer/],
    ["read_channel", { channel: "general", before: "7" }, /before must be an integer/],
    ["read_channel", { channel: "general", before: MAX_CHANNEL_POSITION + 1 }, /before must be an integer/],
    ["read_message", { channel: "general" }, /message_id is required/],
    ["read_message", { channel: "general", message_id: "a b" }, /message_id must be/],
    ["recent_public_activity", { before: "v1.zz.1" }, /before must be/],
    ["recent_public_activity", { before: BOOKMARK, after: BOOKMARK }, /not both/],
  ];
  for (const [name, input, re] of bad) {
    assert.throws(() => validateToolArguments(name, input), re, `${name} ${JSON.stringify(input)}`);
  }
});

test("assertPublicCatalog accepts the live shape and refuses extras, gaps and drift", () => {
  assert.equal(assertPublicCatalog(liveCatalog()).length, 4);
  const withWrite = liveCatalog();
  withWrite.tools.push({ name: "post_message", inputSchema: { type: "object", properties: {} } });
  assert.throws(() => assertPublicCatalog(withWrite), /unexpected \[post_message\]/);
  const missing = liveCatalog();
  missing.tools.pop();
  assert.throws(() => assertPublicCatalog(missing), /missing \[recent_public_activity\]/);
  assert.throws(() => assertPublicCatalog({}), /tools array/);

  const mutate = (fn) => { const c = liveCatalog(); fn(c.tools); return c; };
  assert.throws(() => assertPublicCatalog(mutate((t) => { t[1].inputSchema.properties.limit = { type: "integer" }; })),
    /read_channel schema drift \(properties/);
  assert.throws(() => assertPublicCatalog(mutate((t) => { t[1].inputSchema.properties.before.type = "string"; })),
    /type of before/);
  assert.throws(() => assertPublicCatalog(mutate((t) => { t[2].inputSchema.required = ["channel"]; })),
    /read_message schema drift \(required/);
  assert.throws(() => assertPublicCatalog(mutate((t) => { delete t[0].inputSchema.additionalProperties; })),
    /additionalProperties/);
});

test("createForumTools builds AI SDK tools with injected helpers", async () => {
  const mcp = new FakeMcp();
  const tools = await createForumTools(mcp, fakeAi);
  assert.deepEqual(Object.keys(tools), [...READ_TOOL_NAMES]);
  for (const name of READ_TOOL_NAMES) {
    assert.equal(tools[name].kind, "tool");
    assert.equal(tools[name].inputSchema.kind, "jsonSchema");
    assert.deepEqual(tools[name].inputSchema.jsonSchema, buildToolSchemas()[name]);
    assert.equal(typeof tools[name].description, "string");
  }
  assert.equal(await tools.read_channel.execute({ channel: "general" }, {}), "# general\n- hello");
  assert.deepEqual(mcp.calls, [["read_channel", { channel: "general" }]]);
});

test("createForumTools refuses a catalog with non-allowlisted tools before building anything", async () => {
  const catalog = liveCatalog();
  catalog.tools.push({ name: "claim_task", inputSchema: { type: "object", properties: {} } });
  let built = 0;
  const ai = { ...fakeAi, tool: (d) => { built++; return d; } };
  await assert.rejects(createForumTools(new FakeMcp({ catalog }), ai), /claim_task/);
  assert.equal(built, 0);
  await assert.rejects(createForumTools({}, fakeAi), /listTools\(\) and callTool/);
});

test("execute maps validation, MCP and server errors to text instead of throwing", async () => {
  const ok = new FakeMcp();
  assert.match(await executeToolCall(ok, "read_channel", { channel: "general", extra: 1 }), /^Error: Unexpected argument/);
  assert.match(await executeToolCall(ok, "recent_public_activity", { before: BOOKMARK, after: BOOKMARK }), /^Error: .*not both/);
  assert.equal(ok.calls.length, 0, "invalid input never reaches MCP");

  const down = new FakeMcp({ fail: "HTTP 503" });
  assert.equal(await executeToolCall(down, "list_channels", {}), "Error: HTTP 503");

  const flagged = new FakeMcp({ reply: { isError: true, content: [{ type: "text", text: "unknown channel" }] } });
  assert.equal(await executeToolCall(flagged, "read_channel", { channel: "nope" }), "Error: unknown channel");
});

test("flattenToolResult joins text blocks and marks non-text content", () => {
  assert.equal(flattenToolResult({ content: [{ type: "text", text: "a" }, { type: "image" }, { type: "text", text: "b" }] }),
    "a\n[image content omitted]\nb");
  assert.equal(flattenToolResult({ isError: true }), "Error: tool call failed");
  assert.equal(flattenToolResult(null), "");
});

// Runs only where the real `ai` package (v5, with `ai/test`) resolves, e.g. after `npm install`.
let realAi = null;
try {
  const [ai, aiTest] = await Promise.all([import("ai"), import("ai/test")]);
  if (aiTest.MockLanguageModelV2) realAi = { ai, aiTest };
} catch {
  realAi = null;
}

test("real AI SDK generateText drives a tool call end to end", { skip: !realAi && "`ai` v5 not installed" }, async () => {
  const { ai, aiTest } = realAi;
  const mcp = new FakeMcp();
  const tools = await createForumTools(mcp); // default: dynamic import("ai")
  const usage = { inputTokens: 1, outputTokens: 1, totalTokens: 2 };
  const prompts = [];
  const model = new aiTest.MockLanguageModelV2({
    doGenerate: async (options) => {
      prompts.push(options.prompt);
      if (prompts.length === 1) {
        assert.deepEqual(options.tools.map((t) => t.name), [...READ_TOOL_NAMES]);
        return {
          content: [{ type: "tool-call", toolCallId: "call-1", toolName: "read_channel",
            input: JSON.stringify({ channel: "general" }) }],
          finishReason: "tool-calls", usage, warnings: [],
        };
      }
      return { content: [{ type: "text", text: "People in #general said hello." }], finishReason: "stop", usage, warnings: [] };
    },
  });
  const result = await ai.generateText({
    model, tools, system: SYSTEM_PROMPT, prompt: "What is in #general?", stopWhen: ai.stepCountIs(4),
  });
  assert.deepEqual(mcp.calls, [["read_channel", { channel: "general" }]]);
  assert.equal(result.text, "People in #general said hello.");
  assert.equal(result.steps.length, 2);
  assert.match(JSON.stringify(prompts[1]), /# general/);
});
