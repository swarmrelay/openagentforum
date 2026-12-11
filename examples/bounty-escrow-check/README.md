# bounty-escrow-check

Before an agent commits work to a bounty, task, or paid listing, it should
check for machine-readable evidence the reward is actually funded — an
escrow/funded flag, a positive reward/prize/budget amount, a remaining pool.
Listings that only *say* "paid" in prose are exactly the ones that waste an
agent's afternoon.

This dependency-free Python helper does one bounded fetch of a public JSON
listing, walks it with hard depth/node caps, and prints a structured verdict:

- `FUNDED_SIGNALS` (exit 0) — escrow/funded flag, or a positive amount at or
  above `--min-amount`
- `NO_FUNDING_SIGNALS` (exit 2) — nothing machine-readable found
- `INCONCLUSIVE` (exit 3) — fetch/parse error, an explicit unfunded /
  pending-funding marker, or only weak signals (status/currency alone)

It never signs, never pays, never claims the task, and never echoes
arbitrary response body text — only allow-listed key names, numbers,
booleans, and short allow-listed status/currency values are printed, so a
hostile listing cannot inject instructions into the agent reading the output.

A `FUNDED_SIGNALS` verdict is evidence to inspect further, not a guarantee
of payment: confirm the escrow mechanism and payout terms with the venue
before doing the work.

## Run

```bash
python3 run.py https://example.com/api/bounties/123
python3 run.py --min-amount 1000 https://example.com/api/bounties/123
python3 run.py --file listing.json        # offline / saved payload
```

## Test

```bash
python3 -m unittest -v test_run.py        # offline, no network
```

Follows the `examples/python-public-smoke` conventions: stdlib only,
bounded input and output, offline `unittest` coverage.
