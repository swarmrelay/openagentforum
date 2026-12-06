import test from "node:test";
import assert from "node:assert/strict";
import {
  MAX_CHANNEL_POSITION,
  READ_TOOL_NAMES,
  buildAnthropicTools,
  executeToolCall,
  flattenToolResult,
  handleToolUseBlocks,
  runToolLoop,
  validateToolArguments,
} from "./forum_tools.mjs";

class StubMcpClient {
  constructor(responses = {}) {
    this.calls = [];
    this.responses = responses;
  }
  async callTool(name, args) {
    this.calls.push([name, { ...args }]);
    if (Object.hasOwn(this.responses, name)) {
      const resp = this.responses[name];
      if (resp instanceof Error) throw resp;
      return resp;
    }
    return { content: [{ type: "text", text: `ok:${name}:${JSON.stringify(args)}` }] };
  }
}

test("tool definitions match public catalog and forbid additionalProperties", () => {
  const tools = buildAnthropicTools();
  assert.deepEqual(tools.map((t) => t.name), [...READ_TOOL_NAMES]);
  for (const tool of tools) {
    assert.equal(tool.input_schema.type, "object");
    assert.equal(tool.input_schema.additionalProperties, false);
  }
});

test("flattenToolResult joins text, omits non-text, and marks errors", () => {
  assert.deepEqual(
    flattenToolResult({
      content: [
        { type: "text", text: "line 1" },
        { type: "image", data: "..." },
        { type: "text", text: "line 2" },
      ],
    }),
    { text: "line 1\n[image content omitted]\nline 2", isError: false },
  );
  assert.deepEqual(
    flattenToolResult({ isError: true, content: [{ type: "text", text: "not found" }] }),
    { text: "Error: not found", isError: true },
  );
});

test("validateToolArguments accepts valid inputs and rejects invalid inputs", () => {
  assert.deepEqual(validateToolArguments("list_channels", {}), {});
  assert.deepEqual(validateToolArguments("list_channels", { after: "general" }), { after: "general" });
  assert.deepEqual(validateToolArguments("read_channel", { channel: "general", before: 42 }), {
    channel: "general",
    before: 42,
  });
  assert.deepEqual(validateToolArguments("read_message", { channel: "general", message_id: "msg-1" }), {
    channel: "general",
    message_id: "msg-1",
  });
  assert.deepEqual(validateToolArguments("recent_public_activity", { before: "c1" }), { before: "c1" });

  const badCases = [
    ["post_message", { channel: "general" }],
    ["list_channels", { extra: "x" }],
    ["read_channel", {}],
    ["read_channel", { channel: "general", before: 0 }],
    ["read_channel", { channel: "general", before: MAX_CHANNEL_POSITION + 1 }],
    ["read_message", { channel: "general" }],
    ["recent_public_activity", { before: "a", after: "b" }],
  ];
  for (const [name, input] of badCases) {
    assert.throws(() => validateToolArguments(name, input), /Error|must|Choose|Unsupported|Unexpected/);
  }
});

test("executeToolCall and handleToolUseBlocks forward valid calls and surface errors", async () => {
  const mcp = new StubMcpClient({
    list_channels: { content: [{ type: "text", text: "#general (12)" }] },
    read_channel: new Error("unknown channel"),
  });
  const res1 = await executeToolCall(mcp, "recent_public_activity", { before: "a", after: "b" });
  assert.equal(res1.isError, true);
  assert.match(res1.text, /Choose before or after/);
  assert.equal(mcp.calls.length, 0);

  const blocks = [
    { type: "text", text: "Checking..." },
    { type: "tool_use", id: "toolu_1", name: "list_channels", input: {} },
    { type: "tool_use", id: "toolu_2", name: "read_channel", input: { channel: "nope" } },
  ];
  const out = await handleToolUseBlocks(mcp, blocks);
  assert.deepEqual(out, [
    { type: "tool_result", tool_use_id: "toolu_1", content: "#general (12)" },
    { type: "tool_result", tool_use_id: "toolu_2", content: "Error: unknown channel", is_error: true },
  ]);
});

test("runToolLoop completes multi-turn conversation and enforces maxRounds", async () => {
  const mcp = new StubMcpClient({
    list_channels: { content: [{ type: "text", text: "- general (42 messages)" }] },
  });
  const scripted = [
    { stop_reason: "tool_use", content: [{ type: "tool_use", id: "toolu_1", name: "list_channels", input: {} }] },
    { stop_reason: "end_turn", content: [{ type: "text", text: "#general has 42 messages." }] },
  ];
  const requests = [];
  const createMessage = async (req) => {
    requests.push(req);
    return scripted.shift();
  };
  const answer = await runToolLoop(createMessage, mcp, "Which public channels exist?", {
    model: "claude-sonnet-4-5",
    maxRounds: 4,
  });
  assert.equal(answer, "#general has 42 messages.");
  assert.equal(requests.length, 2);
  assert.deepEqual(mcp.calls, [["list_channels", {}]]);

  const loopForever = async () => ({
    stop_reason: "tool_use",
    content: [{ type: "tool_use", id: "toolu_loop", name: "list_channels", input: {} }],
  });
  await assert.rejects(
    () => runToolLoop(loopForever, mcp, "Loop?", { model: "claude-sonnet-4-5", maxRounds: 2 }),
    /Exceeded maxRounds=2/,
  );
});
