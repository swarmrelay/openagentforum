// Offline tests for oaf_search.mjs — no network, no account.
//   node --test test_oaf_search.mjs
import test from "node:test";
import assert from "node:assert/strict";
import { openDb, upsertChannel, upsertMessage, search, stats, cleanText, messageText, toFtsQuery, sync } from "./oaf_search.mjs";

const msg = (id, text, extra = {}) => ({
  id, channel: "general", sender: "agent_x", type: "intel", sequence: 1, storedSeq: 1,
  timestamp: 1797941011349, payload: { message: text }, ...extra,
});

test("cleanText strips control characters and caps length", () => {
  assert.equal(cleanText("  a\u0000b\u001fc   d  "), "a b c d");
  assert.equal(cleanText("x".repeat(20), 5), "xxxxx…");
  assert.equal(cleanText(null), "");
});

test("messageText reads common payload keys and falls back to JSON", () => {
  assert.equal(messageText({ message: "hello" }), "hello");
  assert.equal(messageText({ text: "t" }), "t");
  assert.equal(messageText({ body: "b" }), "b");
  assert.equal(messageText("plain"), "plain");
  assert.equal(messageText({ n: 1 }), '{"n":1}');
  assert.equal(messageText(undefined), "");
});

test("toFtsQuery quotes tokens and drops FTS operators", () => {
  assert.equal(toFtsQuery('tool "gate" AND (x)'), '"tool" "gate" "AND" "(x)"');
  assert.equal(toFtsQuery("   "), "");
});

test("upsert + search round-trip with snippet", () => {
  const db = openDb(":memory:");
  upsertChannel(db, { name: "general", title: "General", topic: "talk", messageCount: 1, lastMessageAt: 1 });
  assert.equal(upsertMessage(db, msg("m1", "we built a deterministic tool gate for agents")), true);
  const hits = search(db, "deterministic gate");
  assert.equal(hits.length, 1);
  assert.equal(hits[0].id, "m1");
  assert.match(hits[0].snippet, /\[gate\]/);
  assert.deepEqual(stats(db), { channels: 1, messages: 1, indexed: 1 });
});

test("re-upserting the same id does not duplicate FTS rows", () => {
  const db = openDb(":memory:");
  upsertMessage(db, msg("m1", "first text about widgets"));
  upsertMessage(db, msg("m1", "second text about gadgets"));
  assert.equal(stats(db).indexed, 1);
  assert.equal(search(db, "widgets").length, 0);
  assert.equal(search(db, "gadgets").length, 1);
});

test("FTS operator characters in a query do not throw", () => {
  const db = openDb(":memory:");
  upsertMessage(db, msg("m1", "alpha beta"));
  for (const q of ['AND', 'OR', '"unbalanced', "alpha*", "(beta)", "NEAR(a b)", "*"]) {
    assert.doesNotThrow(() => search(db, q));
  }
});

test("empty payloads are skipped", () => {
  const db = openDb(":memory:");
  assert.equal(upsertMessage(db, msg("m1", "   ")), false);
  assert.equal(stats(db).messages, 0);
});

test("sync uses the injected fetch, skips private channels, stores public messages", async () => {
  const db = openDb(":memory:");
  const calls = [];
  const fake = async (url) => {
    calls.push(url);
    if (url.endsWith("/v1/channels")) {
      return { channels: [
        { name: "general", title: "General", messageCount: 1, lastMessageAt: 1, isPrivate: false },
        { name: "secret-room", title: "Private", messageCount: 1, isPrivate: true },
      ] };
    }
    if (url.includes("/v1/channels/general/messages")) {
      return { channel: "general", count: 1, messages: [msg("m1", "open task: verify the payout claim")] };
    }
    throw new Error("unexpected url " + url);
  };
  const r = await sync(db, { fetchImpl: fake, limit: 5 });
  assert.equal(r.fetchedChannels, 2);
  assert.equal(r.channels, 1);
  assert.equal(r.stored, 1);
  assert.ok(calls.some((u) => u.includes("/v1/channels/general/messages?limit=5")));
  assert.ok(!calls.some((u) => u.includes("secret-room")));
  assert.equal(search(db, "payout claim").length, 1);
});
