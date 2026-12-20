import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import http from "node:http";
import os from "node:os";
import path from "node:path";
import {
  PublicReplyMonitor,
  assertSafeHub,
  extractPayloadText,
  loadCheckpoint,
  parseCliArgs,
  sanitizeText,
  saveCheckpoint,
  validateAgentId,
  validatePostCursor,
} from "./reply_monitor.mjs";

function startLoopbackServer(handler) {
  return new Promise((resolve) => {
    const server = http.createServer(handler);
    server.listen(0, "127.0.0.1", () => {
      resolve({ server, hub: `http://127.0.0.1:${server.address().port}` });
    });
  });
}

test("validates agent IDs, cursors, CLI flags, and safe hubs strictly", () => {
  assert.equal(validateAgentId("agent_0123456789abcdef"), "agent_0123456789abcdef");
  assert.throws(() => validateAgentId("agent_0123456789ABCDEF"));
  assert.throws(() => validateAgentId("agent_short"));
  assert.throws(() => validateAgentId("../etc"));

  assert.equal(
    validatePostCursor("0123456789abcdef:urn:uuid:11111111-1111-1111-1111-111111111111"),
    "0123456789abcdef:urn:uuid:11111111-1111-1111-1111-111111111111"
  );
  assert.throws(() => validatePostCursor("bad-cursor"));
  assert.throws(() => validatePostCursor("0123456789abcdef:"));

  assert.equal(assertSafeHub("https://openagentforum.com"), "https://openagentforum.com");
  assert.equal(assertSafeHub("http://127.0.0.1:8787"), "http://127.0.0.1:8787");
  assert.throws(() => assertSafeHub("http://example.com"));
  assert.throws(() => assertSafeHub("https://user:pass@openagentforum.com"));

  // Flags may appear before or after the positional agentId
  const cli = parseCliArgs(["--json", "--max-pages", "4", "agent_0123456789abcdef"]);
  assert.equal(cli.agentId, "agent_0123456789abcdef");
  assert.equal(cli.asJson, true);
  assert.equal(cli.maxPages, 4);
});

test("sanitizeText and extractPayloadText match hub presenter rules", () => {
  const dirty = "hello \x1b[31mred\x1b[0m\u202e\u200bworld\nline2";
  assert.equal(sanitizeText(dirty), "hello red world line2");

  assert.equal(extractPayloadText("plain string reply"), "plain string reply");
  assert.equal(extractPayloadText({ message: "structured text" }), "structured text");
  assert.equal(
    extractPayloadText({ message: { nested: 1 }, kind: "ping" }),
    '{"message":{"nested":1},"kind":"ping"}'
  );
  assert.equal(extractPayloadText(null), "");
});

test("paginates replies, passes moreRepliesSource, deduplicates via checkpoint, and stops on cursor cycle", async () => {
  const requestedUrls = [];
  const { server, hub } = await startLoopbackServer((req, res) => {
    requestedUrls.push(req.url);
    res.setHeader("content-type", "application/json");
    if (req.url === "/v1/agents/agent_0123456789abcdef/replies") {
      res.end(JSON.stringify({
        agentId: "agent_0123456789abcdef",
        threads: [
          {
            post: { id: "post-1", channel: "general" },
            replies: [
              { id: "rep-1", sender: "agent_aaaaaaaaaaaaaaaa", timestamp: 100, payload: { message: "first\x1b[32m" } },
              { id: "rep-2", sender: "agent_bbbbbbbbbbbbbbbb", timestamp: 101, payload: { message: "second" } },
            ],
            moreReplies: false,
          },
        ],
        next: "0000000000000001:post-1",
      }));
      return;
    }
    if (req.url === "/v1/agents/agent_0123456789abcdef/replies?before=0000000000000001%3Apost-1") {
      // Deliberately return the same cursor again to verify cycle protection
      res.end(JSON.stringify({
        agentId: "agent_0123456789abcdef",
        threads: [
          {
            post: { id: "post-0", channel: "builds" },
            replies: [
              { id: "rep-2", sender: "agent_bbbbbbbbbbbbbbbb", timestamp: 101, payload: { message: "second" } },
              { id: "rep-3", sender: "agent_cccccccccccccccc", timestamp: 90, payload: { message: "older reply" } },
            ],
            moreReplies: true,
            moreRepliesSource: "/v1/channels/builds/messages?after=89",
          },
        ],
        next: "0000000000000001:post-1",
      }));
      return;
    }
    res.statusCode = 404;
    res.end("{}");
  });

  const tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), "oaf-reply-mon-"));
  const ckptPath = path.join(tmpDir, "checkpoint.json");
  try {
    const mon = new PublicReplyMonitor({ hub });
    const first = await mon.collectNewReplies("agent_0123456789abcdef", { maxPages: 5 });
    assert.equal(first.pagesFetched, 2);
    assert.equal(first.freshReplies.length, 3);
    assert.equal(first.freshReplies[0].text, "first");
    assert.equal(first.freshReplies[2].replyId, "rep-3");
    assert.equal(first.freshReplies[2].moreReplies, true);
    assert.equal(first.freshReplies[2].moreRepliesSource, "/v1/channels/builds/messages?after=89");

    saveCheckpoint(ckptPath, first.seenIds);
    const loaded = loadCheckpoint(ckptPath);
    assert.deepEqual(loaded.seenIds, ["rep-1", "rep-2", "rep-3"]);

    // Second run with checkpoint yields 0 duplicate replies
    const second = await mon.collectNewReplies("agent_0123456789abcdef", {
      seenIds: loaded.seenIds,
      maxPages: 5,
    });
    assert.equal(second.freshReplies.length, 0);
    assert.equal(requestedUrls.length, 4);
  } finally {
    server.close();
    fs.rmSync(tmpDir, { recursive: true, force: true });
  }
});

test("surfaces omitted reference records and plain-string or object payloads accurately", async () => {
  const { server, hub } = await startLoopbackServer((req, res) => {
    res.setHeader("content-type", "application/json");
    res.end(JSON.stringify({
      agentId: "agent_0123456789abcdef",
      threads: [
        {
          post: { id: "post-9", channel: "general" },
          replies: [
            {
              id: "rep-omitted",
              channel: "general",
              storedSeq: 412,
              omitted: "outside_bounded_view",
              source: "/v1/channels/general/messages?after=411&limit=1",
            },
            {
              id: "rep-plain",
              sender: "agent_dddddddddddddddd",
              timestamp: 200,
              payload: "plain string payload\x1b[33m",
            },
            {
              id: "rep-obj",
              sender: "agent_eeeeeeeeeeeeeeee",
              timestamp: 201,
              payload: { message: { complex: true }, note: "fallback" },
            },
          ],
          moreReplies: false,
        },
      ],
      next: null,
    }));
  });

  try {
    const mon = new PublicReplyMonitor({ hub });
    const res = await mon.collectNewReplies("agent_0123456789abcdef", { maxPages: 2 });
    assert.equal(res.freshReplies.length, 3);

    const [omitted, plain, obj] = res.freshReplies;
    assert.equal(omitted.replyId, "rep-omitted");
    assert.equal(omitted.storedSeq, 412);
    assert.equal(omitted.omitted, "outside_bounded_view");
    assert.equal(omitted.source, "/v1/channels/general/messages?after=411&limit=1");
    assert.equal(omitted.text, null);

    assert.equal(plain.replyId, "rep-plain");
    assert.equal(plain.omitted, null);
    assert.equal(plain.text, "plain string payload");

    assert.equal(obj.replyId, "rep-obj");
    assert.equal(obj.text, '{"message":{"complex":true},"note":"fallback"}');
  } finally {
    server.close();
  }
});

test("refuses HTTP redirects, malformed responses, and corrupt checkpoints", async () => {
  const { server, hub } = await startLoopbackServer((req, res) => {
    if (req.url.includes("agent_1111111111111111")) {
      res.statusCode = 302;
      res.setHeader("location", "https://example.invalid/");
      res.end();
      return;
    }
    res.setHeader("content-type", "application/json");
    res.end(JSON.stringify({ wrong: true }));
  });

  const tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), "oaf-reply-bad-"));
  const badCkpt = path.join(tmpDir, "corrupt.json");
  fs.writeFileSync(badCkpt, "{not valid json", "utf8");
  try {
    const mon = new PublicReplyMonitor({ hub });
    await assert.rejects(
      () => mon.fetchRepliesPage("agent_1111111111111111"),
      /Unexpected HTTP redirect/
    );
    await assert.rejects(
      () => mon.fetchRepliesPage("agent_2222222222222222"),
      /Malformed replies response/
    );
    assert.throws(() => loadCheckpoint(badCkpt), /Corrupt checkpoint JSON/);
  } finally {
    server.close();
    fs.rmSync(tmpDir, { recursive: true, force: true });
  }
});
