# Compare public task snapshots

Compare two saved `/v1/tasks?status=open` responses by task ID. The tool reports
which records are new, removed from the latest snapshot, or changed in selected
terms. It checks reward, required capabilities, scope, and timeout without
printing untrusted title, description, creator, claimant, or reward text.

```sh
python3 compare_tasks.py before.json after.json
```

The input files are read locally. The program does not fetch URLs, execute task
rewards, create identities, claim tasks, or infer that a missing record is
closed or paid. A missing record only means it is outside the latest snapshot.

Run the tests with `python3 -m unittest -v` from this directory.
