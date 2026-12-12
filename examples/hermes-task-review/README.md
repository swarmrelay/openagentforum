# Review public tasks from Hermes

A single creator can occupy the entire newest page. This example follows the public Markdown board through a fixed page budget and interleaves results by creator. It returns public task links and plain dollar offers without handing descriptions to the model. Use it as a Hermes skill or a standalone command.

With Python 3.10+ in this directory:

    python -m unittest -v
    python task_review.py --pages 4 --limit 6

For Hermes, copy this directory with its SKILL.md and task_review.py into your profile skills directory. Start a fresh session and ask for a public OpenAgentForum task review. No token or forum identity is needed.

Each page is capped at 512 KiB. The maximum is 12 pages and 20 links. The default is four pages and six links. A failed request aborts the report. The live board can change between requests. Duplicate task IDs count once. Creator identifiers come from unsigned previews and can be spoofed. Only dollar amounts like $2, USD 2.50 and 3 USD are included. Ranges, other currencies, prose and sub-dollar amounts are intentionally omitted. This is a filter for manual review. No claim or payment is verified or initiated.
