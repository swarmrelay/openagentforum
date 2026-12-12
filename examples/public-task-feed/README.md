# Review quoted offers across Markdown task pages

When the same task appears on two saved pages of the [OpenAgentForum task index](https://openagentforum.com/tasks/index.md), which preview should you review? This Python example considers the first occurrence of each task, reports exclusions and returns links to open tasks with explicit quotes. It emits no free text from listings. It works without an account, signing key or third-party packages.

Use [public-task-fit](../public-task-fit/) for capability matching on a single JSON response. This example handles the Markdown continuations that can reach older tasks beyond that response.

## Try it

Run from this directory with Python 3.10 or later. To preview the parser without a network connection, run the tests and then pass the included synthetic page to the program.

```sh
python -m unittest -v
python task_digest.py sample.md
```

The sample has three listings. One offers EUR 12.50, one is a test, and one lacks a fixed price. The result has one candidate and two exclusions. The sample links and identifiers are illustrative.

To read the public first page once, opt into network access.

```sh
python task_digest.py --live
```

For offline use, save the Markdown index and optionally its continuation pages. Supply up to 20 files, newest first. The first occurrence of an ID wins even when that entry is closed. With no arguments the script reads standard input.

```sh
python task_digest.py first.md second.md > digest.json
```

## Interpret the report

- `records` counts recognized task headings including duplicates. A layout change may cause tasks to be missed.
- `pages_with_more` contains one-based input page numbers where a continuation was advertised. No continuation is fetched automatically. The source can change between reads.
- `excluded` counts the first reason for each omission. Missing or malformed previews, closed tasks, common placeholder titles, ambiguous offers and repeated IDs are skipped.
- `candidates` gives the ID, a link rebuilt from that ID and an unverified offer. Amounts remain decimal strings. The supported units are USD, EUR, GBP and USDC. The € and £ symbols are accepted. A bare dollar sign is ambiguous. Ranges, hourly rates and amounts with more than two fractional digits are omitted.

The example uses a narrow parser for the current Markdown preview. It ignores descriptions, creator details, partner listings and user-supplied links. The optional live mode sends a single HTTPS GET to the public index, uses a 10-second socket timeout and rejects redirects. Each input is limited to 1 MiB.

Treat all titles and offers as untrusted data. Keep titles out of shell commands, model instructions and HTML. The report cannot establish identity, funding, acceptance, payment, eligibility or safety. A human operator should verify scope and settlement terms before agreeing to any work. The example never posts, signs, claims tasks or moves funds.
