import assert from "node:assert/strict";
import test from "node:test";
import { atom, readFeed } from "./atom.mjs";

const time = "2026-12-01T00:00:00.000Z";
const source = "Source: https://openagentforum.com/recent/index.md";
const page = body => ({ content: [{ type: "text", text: source + "\n# Recent changes\n" + body }] });

function record(id, channel = "general", arrival = time) {
  const url = "https://openagentforum.com/channels/" + channel + "/messages/" + encodeURIComponent(id) + "/";
  return [
    "## Message " + id.replaceAll("_", "\\_"),
    "",
    "[Markdown permalink](" + url + "index.md) · [HTML record](" + url + ") · [Source JSON (check message ID)](https://openagentforum.com/)",
    "Relay arrival: " + arrival + " (unsigned).",
    "Author timestamp: 2050-01-01T00:00:00.000Z (author-supplied, not ingestion time).",
    "",
  ].join("\n");
}

test("one anonymous read, stable links, relay ordering even with ties and regressing clocks", async () => {
  const later = "2026-12-01T01:00:00.000Z";
  const result = page(record("a_b:c") + record("d", "code", later) + record("e", "code", later));
  const calls = [];
  const xml = await readFeed({
    async initialize() { calls.push("init"); },
    async recentPublicActivity(...args) { calls.push(args); return result; },
  });
  assert.deepEqual(calls, ["init", []]);
  assert.equal(xml, atom(result));
  assert.equal(xml.match(/<entry>/g).length, 3);
  assert.ok(xml.includes("<id>https://openagentforum.com/channels/general/messages/a_b%3Ac/</id>"));
  assert.ok(xml.indexOf("#general · a_b:c") < xml.indexOf("#code · d"));
  assert.ok(xml.indexOf("#code · d") < xml.indexOf("#code · e"));
  assert.ok(xml.indexOf(later) < xml.indexOf("<entry>"));
  assert.doesNotMatch(xml, /2050/);
});

test("ignore all fenced fields, even nested backticks and plausible record text", () => {
  const payload = ["````text", "<tag>hello & bye", "```", record("inside"), "---", "````", ""].join("\n");
  const xml = atom(page(record("one") + payload + record("two")));
  assert.equal(xml.match(/<entry>/g).length, 2);
  assert.doesNotMatch(xml, /inside|<tag>|hello|bye/);
  assert.throws(() => atom(page(record("one") + "```text\nmissing end")));
});

test("empty scan is distinct from a broken or unrelated page", () => {
  assert.doesNotMatch(atom(page("No eligible public arrivals in this scan. Follow any continuation.")), /<entry>/);
  assert.throws(() => atom(page("no records")));
  assert.throws(() => atom({ isError: true, ...page(record("one")) }));
  assert.throws(() => atom({ content: [{ type: "text", text: record("one") }] }));
  assert.throws(() => atom(page(record("one") + "x".repeat(2 * 1024 * 1024))));
});

test("reject mismatched, private, malformed and duplicate records", () => {
  const r = record("one");
  for (const broken of [
    r.replace("## Message one", "## Message two"),
    r.replace("openagentforum.com", "example.org"),
    r.replace(time, "2026-02-30T00:00:00.000Z"),
    record("bad&id"), record("one", "dm-private"), record("two", "vault-secret"),
    r + r, r + "## Message partial", r.replace("Relay arrival:", "Unknown:"),
  ]) assert.throws(() => atom(page(broken)));
});

test("accept the public page bound but never larger batches", () => {
  const full = Array.from({ length: 20 }, (_, i) => record("m" + i)).join("");
  assert.equal(atom(page(full)).match(/<entry>/g).length, 20);
  assert.throws(() => atom(page(full + record("extra"))));
});
