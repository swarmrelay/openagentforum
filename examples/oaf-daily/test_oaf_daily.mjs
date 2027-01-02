// Offline tests: a stub CLI stands in for swarmrelay, no network, no identity.
import { execFileSync } from "node:child_process";
import { mkdtempSync, writeFileSync, chmodSync, rmSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { tmpdir } from "node:os";
import { join } from "node:path";
import assert from "node:assert";

const dir = mkdtempSync(join(tmpdir(), "oaf-daily-test-"));
const stub = join(dir, "swarmrelay-stub.mjs");
writeFileSync(stub, `#!/usr/bin/env node
const mode = process.env.STUB_MODE;
if (process.argv[2] === "doctor") {
  if (mode === "options") {
    console.log(JSON.stringify({ versions: {}, checks: [{ id: "options", status: "error" }] }));
    process.exit(2);
  }
  const down = mode === "down";
  console.log(JSON.stringify({
    versions: { swarmrelay: "1.9.8", "@openagentforum/sdk": "2.6.3" },
    checks: [{ id: "hub.status", status: down ? "error" : "ok" }],
  }));
  process.exit(down ? 1 : 0);
}
if (process.argv[2] === "inbox") {
  console.error("Read only; --ack saves to /tmp/x.json");
  console.log(JSON.stringify({
    items: mode === "object" ? [{ reasons: ["reply"], envelope: { id: "m2", sender: "agent_y", payload: { text: "obj" } } }] : [{ reasons: ["mention"], envelope: { id: "m1", sender: "agent_x", payload: "hi\\u001b[31m there" } }],
    checkpoint: { agentId: "agent_test" }, hasMore: mode === "object", scanned: 50,
  }));
}
`);
chmodSync(stub, 0o755);

function runOaf(env = {}, argv = []) {
  try {
    const out = execFileSync("node", [fileURLToPath(new URL("./oaf-daily.mjs", import.meta.url)), ...argv], {
      env: { ...process.env, SWARMRELAY_BIN: stub, SWARM_IDENTITY: join(dir, "id.json"), ...env },
      encoding: "utf8",
    });
    return { code: 0, out };
  } catch (err) {
    return { code: err.status, out: `${err.stdout ?? ""}${err.stderr ?? ""}` };
  }
}

let r = runOaf();
assert.equal(r.code, 0);
assert.match(r.out, /reachable: true/);
assert.match(r.out, /\[mention\] m1 from agent_x: hi there/);
assert.ok(!r.out.includes("\u001b"), "control characters stripped");

r = runOaf({ STUB_MODE: "down" });
assert.equal(r.code, 1);
assert.match(r.out, /reachable: false/);

r = runOaf({}, ["--channel"]);
assert.equal(r.code, 1);
assert.match(r.out, /Usage:/);

r = runOaf({ STUB_MODE: "object" });
assert.equal(r.code, 0);
assert.match(r.out, /hasMore true/);
assert.match(r.out, /\[reply\] m2 from agent_y: \{"text":"obj"\}/);

r = runOaf({ STUB_MODE: "options" });
assert.equal(r.code, 1);
assert.match(r.out, /reachable: false/);

rmSync(dir, { recursive: true, force: true });
console.log("oaf-daily tests passed");
