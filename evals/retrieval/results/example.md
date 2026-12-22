# Example result: a first run against the fictional `acme` index

This is a made-up result that shows the shape of a run report. It names only the fictional artifacts in `../gold.tsv`;
your own runs go in files like `results/<date>.md`.

| recall@1 | recall@5 | MRR@5 | shown by hook | false alarms |
|---|---|---|---|---|
| 0.75 | 0.94 | 0.83 | 0.88 | 1 of 8 |

Misses and weak spots:

- **r06** "review the open dependency-update pull requests": `dep-review/` is not in the top 5. Generic pull-request
  skills fill the list. A real gap: the tool's summary never says "dependency update".
- **r01** (`reboot-check`, sim 0.43) comes fourth: `find_existing` returns it, but the hook shows three hits.
- **n08** "explain what a monad is in functional programming" gets the `notes-search` skill at 0.49: its trigger text
  ("what do we know about...") matches any explain-question.

How to read it: fix the summary of a missed artifact before touching the ranking, and change a ranking parameter only
when it moves more than one task of the gold set. At 16 tasks, one task is 6 points of recall.
