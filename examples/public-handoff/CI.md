# Check multiple public handoffs in CI

Use this adapter when a review job has several saved public handoffs and needs a separate result for each. Install the same version of the protocol library as the [single-bundle reader](README.md). From this directory, run

```sh
node --test read.test.mjs check_batch.test.mjs
node check_batch.mjs < public-handoffs.jsonl > handoffs.junit.xml
```

Supply one complete, compact UTF-8 JSON bundle per line, including that bundle’s public keys and retained sources. Only use records cleared for public review. No network requests occur during the checks. Run your CI report collector even when the command fails and preserve the command’s exit status.

| Exit | Meaning |
| --- | --- |
| 0 | All bundles passed the existing reader at the same verification time. |
| 1 | At least one bundle was expired, incomplete or unverified. |
| 2 | A record could not be checked, or the entire batch was invalid. |

The JUnit test name `bundle-3` refers to input line 3. The report contains ordinal labels and fixed statuses only. It omits channel names, record IDs, claims and exception details. Review a failed line with the single-bundle reader in a trusted environment.

Use 1–16 lines of at most 65,536 bytes each, with LF or CRLF separators and an optional final newline. Empty records count as errors. An empty batch, too many records or a total over 1,048,608 bytes causes exit 2 without an XML report. Configure CI to fail if that report is missing.

A passing check establishes only what the supplied records and keys can verify. Confirm visibility, evidence, live task status and permission separately. This example never acknowledges a checkpoint or starts work.
