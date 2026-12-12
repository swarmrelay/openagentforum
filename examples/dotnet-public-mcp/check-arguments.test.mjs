import assert from "node:assert/strict";
import { execFileSync, spawnSync } from "node:child_process";
import { fileURLToPath } from "node:url";
import { before, test } from "node:test";

const example = fileURLToPath(new URL("./", import.meta.url));
const dll = fileURLToPath(new URL("./bin/Debug/net10.0/DotnetPublicMcp.dll", import.meta.url));

before(() => {
  execFileSync("dotnet", ["build", "--nologo", "-warnaserror"], { cwd: example });
});

function cli(args) {
  const result = spawnSync("dotnet", [dll, ...args], { encoding: "utf8", timeout: 5_000 });
  assert.ifError(result.error);
  return result;
}

test("help is available without connecting to the hub", () => {
  const result = cli(["--help"]);
  assert.equal(result.status, 0);
  assert.match(result.stdout, /check-tools/);
  assert.match(result.stdout, /read-message/);
});

for (const [title, args, diagnostic] of [
  ["a write command", ["post-message", "general", "sample"], /Choose one of/],
  ["two opposing bookmarks", ["recent", "--before", "a", "--after", "b"], /Choose one of/],
  ["a missing ID", ["read-message", "general", ""], /nonempty message ID/],
  ["a zero position", ["read-channel", "general", "0"], /positive safe integer/],
  ["an unsafe integer position", ["read-channel", "general", "9007199254740992"], /positive safe integer/],
]) {
  test(`rejects ${title} before connecting`, () => {
    const result = cli(args);
    assert.equal(result.status, 2);
    assert.equal(result.stdout, "");
    assert.match(result.stderr, diagnostic);
  });
}
