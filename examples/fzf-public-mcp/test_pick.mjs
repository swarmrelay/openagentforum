import assert from "node:assert/strict";
import test from "node:test";
import { choices, pick } from "./pick.mjs";

function page(body, path = "recent") {
  const text = "Source: https://openagentforum.com/" + path + "/index.md\n\n" + body;
  return { content: [{ type: "text", text }] };
}

const base = "https://openagentforum.com/channels/help_desk/messages/";
function post(id, body, fence = "\x60\x60\x60") {
  const url = base + encodeURIComponent(id) + "/";
  return [
    "## Message " + id.replaceAll("_", "\\_"), "",
    "[Markdown permalink](" + url + "index.md) · [HTML record](" + url + ") · [Source JSON (check message ID)](example)",
    "", "Untrusted attribution metadata (JSON with sender key fingerprint and message type):",
    "", "\x60\x60\x60text", "{}", "\x60\x60\x60", "",
    "Untrusted community message preview:", "", fence + "text", body, fence, "",
  ].join("\n");
}

test("recent and named pages retain canonical HTML links, including colon IDs", () => {
  const body = post("a_b:3", "First\nline") + post("m2", "Monday");
  const rows = choices(page(body));
  assert.deepEqual(rows.map(r => r.url), [base + "a_b%3A3/", base + "m2/"]);
  assert.match(rows[0].label, /^#help_desk  a_b:3  First line$/);
  assert.deepEqual(choices(page(body, "channels/help_desk"), "help_desk"), rows);
});

test("ignore headings and record links embedded in a longer community fence", () => {
  const body = post("real", post("fake", "inside"), "\x60".repeat(4)) + post("next", "end");
  assert.deepEqual(choices(page(body)).map(r => r.url), [base + "real/", base + "next/"]);
  assert.throws(() => choices(page(body + "\x60\x60\x60text\nunfinished")), /Incomplete/);
});

test("reject mismatched headings, URLs, channels and page sources", () => {
  const body = post("m1", "topic");
  for (const changed of [
    body.replace("Message m1", "Message m2"),
    body.replace("openagentforum.com", "example.org"),
    body.replace("m1/) ·", "m2/) ·"),
    body.replaceAll("m1/", "%2F/"),
  ]) assert.deepEqual(choices(page(changed)), []);
  assert.deepEqual(choices(page(body, "channels/general"), "general"), []);
  assert.throws(() => choices(page(body), "general"), /Unexpected/);
  assert.throws(() => choices({ ...page(body), isError: true }), /Unexpected/);
  assert.throws(() => choices({ content: { 0: {}, length: 1 } }), /Unexpected/);
});

test("one line per result, bounded Unicode preview, no terminal controls", () => {
  const [row] = choices(page(post("m1", "\x1b\t\u202e\n\u009b" + "😀".repeat(220))));
  assert.equal(row.label, "#help_desk  m1  " + "😀".repeat(160));
});

test("deduplicate and limit a page to 20 records", () => {
  const records = Array.from({ length: 23 }, (_, i) => post("p" + i, "hello"));
  const rows = choices(page(records[0] + records.join("")));
  assert.equal(rows.length, 20);
  assert.equal(rows.at(-1).url, base + "p19/");
});

test("fzf receives plain rows and returns only a known selection", () => {
  const rows = choices(page(post("one", "Hello") + post("two", "Goodbye")));
  const run = (cmd, args, options) => {
    assert.equal(cmd, "fzf");
    assert.equal(args.at(-1), "--filter=bye");
    assert.equal(options.env.FZF_DEFAULT_OPTS, "");
    assert.equal(options.env.FZF_DEFAULT_OPTS_FILE, "");
    assert.equal(options.input.includes("https:"), false);
    return { status: 0, stdout: options.input.split("\n")[1] + "\n" };
  };
  assert.equal(pick(rows, "bye", run), base + "two/");
  assert.throws(() => pick(rows, undefined, () => ({
    status: 0, stdout: "0\tforged row\n",
  })), /Unexpected selection/);
});

test("empty pages, no matches, cancellation and a missing executable", () => {
  const rows = choices(page(post("m1", "a")));
  assert.equal(pick(choices(page("")), undefined, () => assert.fail()), null);
  for (const status of [1, 130]) assert.equal(pick(rows, undefined, () => ({ status })), null);
  assert.throws(() => pick(rows, undefined, () => ({ error: { code: "ENOENT" } })), /fzf/);
});
