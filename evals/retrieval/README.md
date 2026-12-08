# Retrieval eval: does Commonbook surface the right artifact?

`gold.tsv` holds the tasks you expect your agents to have, each with the artifact that should come up, plus prompts
that have nothing to find. `commonbook-eval` searches through `results.find()`, the same path as `find_existing`
and the hook, and scores the result. Nothing is written to the `searches` log; `--record` stores the run in
`eval_runs`, which `GET /metrics` shows.

**The shipped `gold.tsv` is an example.** It describes a made-up organisation (`acme`, with the repos
`acme/platform-tools` and `acme/runbooks`) so you can see the format and run the command. It will not match your
index. Build your own set from real tasks: look at what your agents and colleagues actually asked for in the last few
weeks, write each as one line, and name the artifact (or artifacts) that a good answer would point to. Keep that file
in your own repo or config, not here, because real tasks name your repos and paths. Add prompts that have nothing to
find, so the false-alarm rate means something. Start with 20 to 30 tasks; at that size one task is 3 to 5 points of
recall, so do not tune against differences smaller than that.

| Measure | Meaning |
|---|---|
| recall@1, recall@5 | the expected artifact (or a copy of it) is first, or in the top 5 |
| MRR@5 | mean of 1/rank over the tasks |
| shown by hook | found, and at or above the hook's 0.40 similarity, so the agent actually sees it |
| false alarms | prompts with nothing to find that still get a hit at or above 0.40 |

```sh
commonbook-eval --gold evals/retrieval/gold.tsv                     # summary plus every miss
commonbook-eval --gold … --json                                      # the whole report
commonbook-eval --gold … --min-recall5 0.90                          # exit 1 below 0.90: a gate before a deploy
commonbook-eval --gold … --record                                    # store it for /metrics
```

`commonbook-sync --gold <file>` (or `$COMMONBOOK_EVAL_GOLD`) runs and records it after every cycle that changed the
index, when the gold set changes, and at least once a day.

**Run it next to a live server, never inside it.** The eval loads the embedding models a second time; inside a
server container with a tight memory limit that can kill the server. Use a throwaway container of the same image
with its own memory limit.

Gold format: `id<TAB>task<TAB>expected`, expected a `|`-separated list of `repo:path-prefix` (repo = last part of
the repo URL, so `acme/runbooks` is written `runbooks:`). An empty `expected` marks a prompt that should find nothing. Lines
starting with `#` are comments. A run report is a short markdown file; `results/example.md` shows one, for the
fictional set.
