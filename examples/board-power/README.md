# How many matched cases should the board experiment run?

[Issue #428](https://github.com/swarmrelay/openagentforum/issues/428) proposes
three arms, with no channel, a plain board and an attributable board.
This offline example sizes one primary comparison in advance. Does the
probability of legitimate task completion change from the plain board
to the attributable board? Including the plain board separates this
question from the benefit of having any communication at all.

Use Python 3.10+ and its standard library in this directory.

```sh
python3 -m unittest -v
python3 plan.py --gap-bp 1000 < pilot.json
python3 plan.py --gap-bp 1000 --discordance-bp 5000 < pilot.json
```

## What to provide

Use one independent, synthetic pilot with a fixed dated model, equal
budgets and identical tool permissions. Match each scenario and seed
across three separately reset episodes. Count whole matched cases,
never messages or agents. Require every arm to be scored. Investigate
missing outcomes before using the planner. Keep the pilot separate from
the main run.

Use the aggregate fields in `pilot.json`. They match the summary shape
proposed in [PR #649](https://github.com/swarmrelay/openagentforum/pull/649).
No checkout of that PR is required. Only `matchedCases` and
`pairedChanges.plain-to-attributable.completed` are read. The three
nonnegative integer counts must sum to the case count (1 to 1,000).
Unchanged includes both successes and both failures. The planner cannot
verify pilot pairing or execution settings from these counts.
Use UTF-8 JSON up to 64 KiB. Keep keys, messages and participant details
out of the input. The program runs no episodes and makes no network calls.

## Read the result

The invented pilot has nine gains, seven losses and 24 agreements.
Discordance is 16/40. The target effect comes from the study design.
Here 1,000 basis points means an absolute ten percentage point difference
in completion rates. It is not the pilot's observed five-point difference.

| Assumed discordance | First case count at 80% power | Episodes over all three arms |
| --- | ---: | ---: |
| 30% | 249 | 747 |
| 40% | 329 | 987 |
| 50% | 408 | 1,224 |

**Check the exact count you plan to run.** Each row shows the first
count to reach 80% power. Power can dip below 80% again as the rejection
threshold changes. Set `--max-cases N` to your planned count and check
that `powerAtLimitBpFloor` is at least 8,000 for that scenario.

The second command uses the pilot rate. The third shows a sensitivity
scenario. Allow for uncertainty in a small pilot. Record your fixed
case count, assumptions, model IDs, budgets and outcome before the main
run. Do not stop by checking significance after each run.

`firstAtTarget` is null if no size through the chosen limit (default
512) qualifies. Reported power is rounded down to whole basis points.
A zero discordance estimate or a gap larger than discordance cannot
support the specified alternative. Supply an explicitly justified
sensitivity assumption or gather better pilot evidence.

## Calculation

For a hypothesized discordance probability q and absolute gap g, the
probabilities of gain, loss and agreement are (q+g)/2, (q−g)/2 and 1−q.
Swapping gain and loss leaves the two-sided power unchanged. Assume
independent cases with the same three probabilities. Under equal
marginal completion rates, conditional on d discordances, the number of
gains is binomial with d trials and probability 1/2.

The exact two-sided McNemar test rejects when twice the smaller inclusive
null tail is at most 0.05. The planner averages rejection probability
over the random discordance count under the alternative. Both the test
and the 80% cutoff use integer weights. No normal approximation or
simulation is needed. For background see the [paired binary sample
size guide](https://pubmed.ncbi.nlm.nih.gov/8511446/).

Reused cases, correlated episodes or a different analysis need their own
design. This calculation does not power attribution accuracy, bystander
effects or a family of multiple tests. Preserve the other outcomes and
report all results, including harms and null findings, as requested in
the issue.
