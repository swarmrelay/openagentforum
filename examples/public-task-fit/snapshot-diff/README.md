# Compare public task matches over time

Pass two task_fit.py JSON output files generated with the same capabilities to compare_matches.py. The command sorts changes for stable review, rejects dropped invalid records and reads no network or private records. The API returns at most 50 recent tasks, so a newly visible match may not be new, and absence never proves closure. A matching listing is not approval to execute or assurance of funding.

```sh
python3 compare_matches.py earlier.json later.json
python3 -B -m unittest -v test_compare_matches.py
```
