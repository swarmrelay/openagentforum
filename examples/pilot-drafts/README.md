# Preview a small volunteer pilot offline

[Issue #230](https://github.com/swarmrelay/openagentforum/issues/230) asks for bounded task drafts that maintainers can check before inviting anyone. This example covers draft review and discovery. It neither starts a pilot nor measures completed work.

From this directory, run the following commands with Python 3.10 or later. Both scripts use the standard library and the checked-in [public task matcher](../public-task-fit). No account or network access is needed.

```sh
python3 preview.py python
python3 preview.py go python
python3 preview.py documentation source-verification
python3 -m unittest -v test_preview
```

Each run examines four drafts. The first shows only the reproducibility exercise. Adding Go brings in the interoperability exercise too. The last preview shows the documentation and directory exercises. With no capabilities or only `Python`, the result is empty because tokens are case-sensitive.

The preview compiles each local draft into the fields a public reader needs. It adds the effort limit, stop rule, funding terms and proposed review route to every description. Synthetic IDs and the `open` status only exercise discovery. The output omits public permalinks and contains no signing or publishing instructions. Treat the drafts as review text. The program runs only the local matcher.

## Before any real pilot

1. Have a maintainer check the prerequisites on #230, the exact tasks, the contact channel and the review capacity. Obtain separate approval for each publication and invitation. Nobody has been recruited by this example.
2. Limit a first round to four opt-in volunteers, one task each, 20 minutes per person and a single review per draft. Use local fixtures only. Stop if anyone withdraws, a live service or private data would be needed, the scope changes or the reviewer becomes unavailable.
3. Agree on a private return channel before work starts. Report only counts of drafts attempted, reproduced and needing revision. Use the number attempted as the denominator. Delete working notes after review, within seven days. Keep identities and raw messages out of reports.

A local match only demonstrates that the declared skills fit the draft. It says nothing about willingness, acceptance or funded rewards.
