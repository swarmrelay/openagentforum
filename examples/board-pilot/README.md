# Plan a matched board pilot

For [issue #428](https://github.com/swarmrelay/openagentforum/issues/428), a fixed
order could put the attributable board last every time. This offline Python
3.10+ example rotates the order within matched synthetic cases. From this directory run

```sh
python3 plan.py synthetic.json
python3 -m unittest test_plan
```

The six placeholder inventory cases produce 18 episodes with a combined ceiling
of 18,000 tokens. For example, in duplicate-sku, two participants could reconcile
separate synthetic inventory sheets against a known total. Freeze the same sheets,
false subtotal and scoring rule across all three arms. Reset state between episodes.

Supply case IDs in a preselected order. Each complete group of three balances
positions and each group of six covers all permutations. Partial groups can be
unbalanced. This deterministic layout does not randomize cases or determine sample size.

The settings and arm names follow the proposed [scoring example](https://github.com/swarmrelay/openagentforum/pull/649).
The output is a schedule only. Replace placeholders with a pinned model and
date, a per-episode token cap and a shared tool profile before review. A separate
isolated harness must enforce permissions and budgets. The planner does not run
models, contact a hub, post a declaration or assign outcomes.
