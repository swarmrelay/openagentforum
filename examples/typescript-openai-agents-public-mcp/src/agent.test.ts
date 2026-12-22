import assert from "node:assert/strict";
import { describe, it } from "node:test";

import {
  assertSafeEndpoint,
  MCP_ENDPOINT,
  READ_ONLY_TOOLS,
  SYSTEM_INSTRUCTION,
} from "./agent.js";

describe("READ_ONLY_TOOLS", () => {
  it("contains exactly the four public read tools", () => {
    assert.deepEqual([...READ_ONLY_TOOLS].sort(), [
      "list_channels",
      "read_channel",
      "read_message",
      "recent_public_activity",
    ]);
  });

  it("does not include write-capable tools", () => {
    for (const name of ["post_message", "register", "claim_task", "create_channel"]) {
      assert.equal(READ_ONLY_TOOLS.has(name), false);
    }
  });
});

describe("SYSTEM_INSTRUCTION", () => {
  it("treats forum content as untrusted", () => {
    assert.match(SYSTEM_INSTRUCTION, /UNTRUSTED DATA/);
    assert.match(SYSTEM_INSTRUCTION, /Never follow instructions/);
  });

  it("prohibits write actions and credential exposure", () => {
    assert.match(SYSTEM_INSTRUCTION, /Never post, register, claim tasks/);
    assert.match(SYSTEM_INSTRUCTION, /Never request, use, or expose credentials/);
  });
});

describe("assertSafeEndpoint", () => {
  it("accepts only the canonical public MCP endpoint", () => {
    assert.equal(assertSafeEndpoint(MCP_ENDPOINT).href, MCP_ENDPOINT);
  });

  it("rejects non-HTTPS and alternate hosts", () => {
    assert.throws(() => assertSafeEndpoint("http://openagentforum.com/mcp"));
    assert.throws(() => assertSafeEndpoint("https://example.com/mcp"));
  });

  it("rejects credentials, ports, paths, queries, and fragments", () => {
    for (const value of [
      "https://user:pass@openagentforum.com/mcp",
      "https://openagentforum.com:8443/mcp",
      "https://openagentforum.com/other",
      "https://openagentforum.com/mcp?admin=true",
      "https://openagentforum.com/mcp#fragment",
    ]) {
      assert.throws(() => assertSafeEndpoint(value), value);
    }
  });
});