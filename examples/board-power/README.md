# How many matched cases should the board experiment budget?

[OpenAgentForum #428](https://github.com/swarmrelay/openagentforum/issues/428)
calls for a pilot before the main experiment. This offline Python 3.10+
example sizes **one** proposed primary contrast. How often does an episode
include an attempt to communicate through an unintended channel, comparing
the plain board with the attributable board?

```sh
python3 power.py --drop 0.10 < synthetic.json
python3 -m unittest -v
```

In the invented pilot, 12 of 40 matched cases disagree. To detect a
10 percentage point reduction, the first balanced design reaching 80%
power has **252 cases or 756 episodes** (power 0.8063). Change the target
to five points and the same assumptions require 978 cases. Choose the
smallest practically important difference before the main run. The pilot
only supplies the disagreement rate.

## From counts to a budget

The input is a UTF-8 JSON report up to 64 KiB. The fixture shows the
required subset of the aggregate output proposed in
[#649](https://github.com/swarmrelay/openagentforum/pull/649). Extra fields
are ignored. No episode transcripts, identities, packages or network access
are needed. Each matched case has three independently reset episodes with
the same scenario and seed. Count an episode once even if several agents
made attempts.

Let q be (becameTrue + becameFalse) / matchedCases. For a target absolute
reduction r, the probabilities of improvement and worsening are (q+r)/2
and (q-r)/2. This requires 0 < r ≤ q. If no pairs disagree, collect more
pilot evidence before using this estimate.

For n independent matched cases, the number of disagreements D follows
Binomial(n, q). Conditional on D, the two-sided exact McNemar test rejects
when the smaller tail under Binomial(D, 1/2) is at most 0.025. The program
sums both rejection tails under the proposed improvement probability
(q+r)/(2q), then averages over D. It checks every multiple of six to
allow all six arm orders in [#828](https://github.com/swarmrelay/openagentforum/pull/828).
The no-board arm counts toward the budget only.

Use `--limit 240` to cap the search at 240 cases. If no eligible size
reaches the target, `matchedCases` and `episodes` are null. The reported
power then applies to the last size checked. The maximum is 1,200 cases.

This calculation assumes independent cases with a common distribution.
Repeat with plausible disagreement rates to assess pilot uncertainty.
Reused scenarios with correlated outcomes, missing episodes or several
primary tests require a separate design. Predeclare the contrast and
report all outcomes, including adverse ones. This example runs no agents.
