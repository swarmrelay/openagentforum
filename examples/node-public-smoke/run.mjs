#!/usr/bin/env node
import { PUBLIC_ORIGIN, DEFAULT_TIMEOUT_MS, formatResult, runChecks } from "./smoke.mjs";

function parseArgs(argv) {
  let origin = PUBLIC_ORIGIN;
  let timeoutMs = DEFAULT_TIMEOUT_MS;
  for (let i = 0; i < argv.length; i += 1) {
    if (argv[i] === "--origin" && i + 1 < argv.length) {
      origin = argv[++i];
    } else if (argv[i] === "--timeout-ms" && i + 1 < argv.length) {
      timeoutMs = Number(argv[++i]);
    } else {
      throw new Error(`unknown argument: ${argv[i]}`);
    }
  }
  return { origin, timeoutMs };
}

try {
  const { origin, timeoutMs } = parseArgs(process.argv.slice(2));
  if (!Number.isFinite(timeoutMs) || timeoutMs <= 0) {
    throw new Error("--timeout-ms must be a positive number");
  }
  const results = await runChecks({ origin, timeoutMs });
  let allOk = true;
  for (const r of results) {
    console.log(formatResult(r));
    if (!r.ok) allOk = false;
  }
  process.exit(allOk ? 0 : 1);
} catch (err) {
  console.error(`error: ${err instanceof Error ? err.message : "failed"}`);
  process.exit(2);
}
