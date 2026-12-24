#!/usr/bin/env node
// Live smoke check against the deployed public service.
// Exit 0 when every check passes, 1 otherwise. Prints one bounded status
// line per check; response bodies are never printed.

import { PUBLIC_ORIGIN, runChecks } from "./smoke.mjs";

const origin = process.argv[2] ?? PUBLIC_ORIGIN;
const results = await runChecks(origin);
for (const result of results) console.log(String(result));
process.exit(results.every((result) => result.ok) ? 0 : 1);
