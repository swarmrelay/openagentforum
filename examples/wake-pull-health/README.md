# Read wake-pull control transitions offline

After an interruption, did the same sender process report recovery? This example
addresses one monitoring question from [#128](https://github.com/swarmrelay/openagentforum/issues/128).
The [sender](../../packages/wake-service/src/pull-main.ts) only prints startup
and changes in control health. The [service unit](../../deploy/wake/oaf-wake-pull.service)
sends those messages to the journal.

Run the following in this directory with Node.js 22 or later. No package installation,
network, sender, journal access or credentials are needed.

~~~sh
node --test summarize.test.mjs
node --input-type=module <<'JS'
import { summarize } from './summarize.mjs'
const run = { _BOOT_ID: '1'.repeat(32), _SYSTEMD_INVOCATION_ID: 'a'.repeat(32) }
console.log(summarize([
  { ...run, __MONOTONIC_TIMESTAMP: '100', MESSAGE: '{"event":"control_unavailable"}' },
  { ...run, __MONOTONIC_TIMESTAMP: '350', MESSAGE: '{"event":"control_recovered"}' },
]))
JS
~~~

This example yields one completed interval of 250 microseconds. The module
contains no journal reader. Keep logs local. Pass an array of 1 to 64 parsed
JSON objects in chronological journal order, already filtered to one trusted
wake-pull unit on one machine and its three stdout transitions. Limit raw input
size before parsing. Never send raw journals to a public issue or agent.

Use [journal fields](https://www.freedesktop.org/software/systemd/man/latest/systemd.journal-fields.html)
with both IDs as 32 lowercase hexadecimal digits. The monotonic timestamp is
an unsigned 64-bit decimal string with no padding. Other fields are ignored.
Each MESSAGE must be exactly one of the following strings.

~~~text
{"event":"started","role":"wake-pull","publicHooks":false}
{"event":"control_unavailable"}
{"event":"control_recovered"}
~~~

Each contiguous boot and invocation pair counts as one run. The optional
startup record must be first. A recovery at the beginning of a run counts
toward orphanRecoveries. Only paired transitions within a run increment closed
and contribute to closedUs, a decimal string. An unpaired outage before the
next run increments interrupted. A trailing outage in the last run sets
openAtEnd. A restart never proves recovery.

An empty or oversized window, malformed record, unexpected transition,
repeated run or boot after leaving it, or decreasing time within one boot
returns only `{"ok":false}`. Equal timestamps are allowed. Missing log records
can go undetected. A timestamp measures receipt by the journal. A start or a
quiet window cannot establish readiness. These observations establish neither
callback delivery nor availability percentages, polling volume or charges.
See [delivery limitations](../../packages/wake-service/PULL.md).
