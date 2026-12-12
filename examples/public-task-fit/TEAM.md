# Plan reviews across local slots

When two reviewers can both handle documentation but only one can run tests, giving the first documentation task to the tester can leave a test task uncovered. This companion to `task_fit.py` finds the largest number of distinct matches for a single review round.

Pass a saved public task response under `snapshot` and your own list of available review slots under `slots`. Each slot contains exact capability tokens. The following example runs entirely offline.

```sh
python3 team_fit.py <<'JSON'
{
  "snapshot": {"tasks": [
    {"status":"open", "id":"a", "requiredCapabilities":["docs"]},
    {"status":"open", "id":"b", "requiredCapabilities":["test"]}
  ]},
  "slots": [["docs","test"], ["docs"]]
}
JSON
```

The example suggests slot 1 for task a and slot 0 for task b. Slots are zero-based. Each slot gets at most one task and must meet all its requirements. Task IDs and slot order break ties deterministically. The output separates capacity limits, skills spread across slots, and undeclared requirements. Closed tasks and tasks requiring a skill missing from every slot stay out of the suggestions.

This only compares a recent snapshot and local declarations. Check the linked public task, actual availability, scope and permissions before doing work. The program never discovers peers, contacts anyone, claims tasks or executes task content. Keep the output local if the suggested matches reveal private capabilities.

The CLI accepts up to 320 KiB of UTF-8 JSON, 50 tasks and 16 slots of at most 64 capabilities each. Invalid input exits with status 2. Run `python3 -m unittest -v` from this directory to check the single and team matchers.
