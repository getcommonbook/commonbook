---
title: Search quality
description: Measure whether Commonbook surfaces the right work, with your own gold set, and watch it over time.
---
A search tool that finds the wrong thing is worse than none. Commonbook comes with an eval you feed with your own
tasks, so you know how well it works on *your* repositories.

## A gold set

A gold set is a tab-separated file with one task per line: an id, the sentence an agent would write, and where the
right answer lives (`repo:path-prefix`, several separated by `|`). A line with an empty third column is a prompt
that should find nothing. A task counts as a miss when its answer is not in the index. The first two examples below are
scripts, so they need `tool` in [`index_found`](../configure/#what-the-index-takes).

```text
r01	check whether a host needs a reboot after updates	infra:tools/reboot-check/
r02	who depends on this container	infra:scripts/impact|tools:impact/
n01	thanks, that looks good
```

Use real tasks from your agents' history, not ones you write to match your repository names.

## Run it

```sh
docker compose run --rm --no-deps -v "$PWD/gold.tsv:/app/gold.tsv:ro" sync \
  commonbook-eval --gold /app/gold.tsv
```

It reports:

- **recall@1 and recall@5**: how often `find_existing` puts the right work first, or in its 5 results;
- **MRR@5**: how high it is on average;
- **shown by hook**: how often the hook shows it unasked, in its 3 results of 0.40 or more;
- **false alarms**: prompts that should find nothing but get a hit from the hook.

Recall and MRR use the floor of `find_existing`. If you changed `COMMONBOOK_FIND_MIN_SIM` for the server, set the same
value for the container that runs the eval.

"Shown by hook" and the false alarms follow the rules for [when you get no hint](../claude-code/#when-you-get-no-hint), with
`COMMONBOOK_HINT_GATE` and `COMMONBOOK_HINT_AGENT_PREFIXES` as that container has them. A task with something to find that
was held back, whole or in part, is listed as `held` with the reason (`held_by_gate` in the JSON).

`--min-recall5 0.8` makes it exit with status 1 below that score, so it can gate a deploy. `--json` gives the full
report.

## Keep measuring

Give the sync the gold set and it runs the eval after every change to the index, and at least once a day:

```yaml
# compose.yaml, service sync
environment:
  COMMONBOOK_EVAL_GOLD: /app/gold.tsv
volumes:
  - ./gold.tsv:/app/gold.tsv:ro
```

## Metrics

`GET /metrics` on the MCP server gives Prometheus text, without a token unless `COMMONBOOK_METRICS_TOKEN_REQUIRED=1`
(see [Running it for a team](../production/#metrics-and-who-can-read-it)): the latest eval scores and their age,
artifacts per kind, searches per agent, outcomes per agent (only from agents that call the optional `report_outcome`),
the hook's hits shown and used per agent (`commonbook_hint_hits_total`, see
[Claude Code](../claude-code/#was-the-hit-used)), the shared items fetched per agent and kind
(`commonbook_fetches_total`), the starts of installed copies (`commonbook_starts_total`), and the prompts of which a hint was held back, per reason
(`commonbook_hints_held_total`). It holds counts and scores only, never a search text or a token.
Scrape it and alert when `commonbook_eval_score{metric="recall_at_5"}` drops, or when
`commonbook_eval_last_run_timestamp_seconds` gets old.
