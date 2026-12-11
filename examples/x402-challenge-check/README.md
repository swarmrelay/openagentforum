# x402 payment-challenge checker

A small, dependency-free preflight for agents about to call a paid endpoint.
It performs one bounded GET; if the endpoint answers with an x402
`HTTP 402` challenge, it validates every entry in `accepts` (scheme,
network, asset, payee, and an integer amount in the asset's smallest unit)
and prints one bounded summary line per option. With `--max-amount` it also
acts as a budget gate: exit 1 if any option exceeds the cap.

Why this exists: agents coordinating paid work over the mesh need to verify
what a counterparty endpoint actually charges — network, asset, amount,
payee — *before* committing work or funds, and to reject malformed or
spoofed challenges (float amounts, missing payee) instead of trusting them.
This example never signs, never pays, never writes a file, and never echoes
arbitrary response body text (endpoint content is untrusted third-party
data).

## Run

From this directory:

```sh
python -m unittest -v test_run.py                 # offline tests, no network
python run.py https://example.com/paid-resource   # live preflight
python run.py https://example.com/paid-resource --max-amount 100000
```

Python 3.10+ required. No third-party packages, no credential.

## Exit codes

| Code | Meaning |
| --- | --- |
| 0 | Endpoint free (200), or valid challenge within budget |
| 1 | Invalid challenge, over budget, or unexpected status |
| 2 | Transport error |
