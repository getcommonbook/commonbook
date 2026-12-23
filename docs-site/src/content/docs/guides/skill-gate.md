---
title: Skill gate
description: A pull-request gate for a repository of Claude skills - structure, security, and an eval with and without the skill.
---
When skills live in git, a pull request is the place to check them. The skill gate is one Python file that runs in
GitHub Actions or Gitea Actions on every pull request that changes a skill.

## The three checks

1. **Structure.** `SKILL.md` starts with frontmatter that has a `name` equal to the folder name (lowercase with
   dashes) and a `description` of 20 to 1024 characters, and has instructions after it.
2. **Security.** No secrets, no `curl … | sh`, no decoded payload piped into a shell, no `rm -rf /` or `~`, no
   `chmod 777`, no reads of credential files, no hidden unicode (bidi controls, zero-width characters) and no
   prompt-injection text. Every file of the skill is scanned, whatever its extension, and a command that goes on after
   a backslash or a pipe is read as one line. In `.ini`, `.cfg`, `.conf`, `.properties` and `.env` files a password
   without quotes counts too. A text file over 512 KiB fails; of a larger binary the first 512 KiB are scanned. A skill
   that fails here is never sent to a model.
3. **Eval.** Every case in `evals/<name>.json` runs twice: with the skill as system prompt, and without it. The
   skill passes when it reaches `min_pass` (80% by default) **and** does better than no skill at all. A skill that
   adds nothing fails, however well it scores.

Structure and security need nothing and always block. The eval needs one secret, see below.

A changed file under `skills/` that belongs to no skill fails the gate as well: one outside a folder
`skills/<name>/` with a `SKILL.md` in it, such as a skill nested one folder deeper, or scripts that stay behind when the
`SKILL.md` is removed. Removing a skill as a whole is fine.

:::caution
The gate is a lint, not a security boundary. It catches mistakes and the obvious tricks, and it cannot prove a skill
is safe. Review skills as you would review code that runs on your machines.
:::

The workflow, not the pull request, owns the bar. An eval file cannot lower it: `min_pass` is raised to the floor set
by `SKILLGATE_MIN_PASS` (default 0.8), and `"allow_no_gain": true` only counts when the workflow sets
`SKILLGATE_ALLOW_NO_GAIN=1`. Eval files are bounded in size, number of cases, prompt and regex length, and a regex
may not repeat a group that holds a quantifier or an alternation (`(a+)+`, `(a|a)*`). Symlinks inside a skill or
its eval fail the gate, so a pull request cannot make it read a file of the runner.

## What a pull request cannot change

The gate holds secrets, so the workflow is built so that nothing from the pull request is ever executed:

- **Forks get no secrets, so they are skipped.** The workflow runs on plain `pull_request`. Its first step compares the
  head repository with this one; for a pull request from a fork it prints a notice and skips the rest of the job, which
  ends green. The gate runs for pull requests from branches of the same repository, on the merge commit, which is read
  as data.
- **The gate and its dependencies come from the base commit, by SHA.** The workflow reads
  `github.event.pull_request.base.sha` through an environment variable, checks it is 40 hex digits, and takes
  `.skillgate/skillgate.py`, `requirements.txt`, `package.json` and `package-lock.json` with `git show <sha>:...`.
  It never looks the base up by a branch or tag name: a pull request can push a tag called `origin/main`, and git
  resolves a tag before a remote branch. The checkout also fetches no tags and keeps no credentials.
- **Dependencies are hash-checked.** `anthropic` is installed with `uv pip install --require-hashes --only-binary
  :all:` from `requirements.txt` (the sha256 of every file of `anthropic` and all its dependencies), and the
  `claude` CLI with `npm ci` from `package-lock.json` (sha512 integrity for every package). Both run with no
  secrets. Regenerate them on purpose: `uv pip compile --universal --generate-hashes` and
  `npm install --package-lock-only`.
- **No configuration of the pull request is read.** uv is installed before the checkout and runs with
  `--no-config` (a `uv.toml` or `[tool.uv]` in the pull request could point it at another package index), `HOME`
  and `XDG_*` point at a temp folder, and the gate runs as `python -I` (no `PYTHONPATH`, no script folder on the
  import path).
- **The secrets are only on the last step, and that step never works inside the checkout.** It runs from a temp
  folder and reads the pull request only through `--root`.

### Protect the workflow: CODEOWNERS and required review

With plain `pull_request` the workflow file comes from the pull request itself. A pull request from a branch of the
same repository can therefore edit `.github/workflows/skill-gate.yml` and read the secrets. Close that route with
review: put `.github/`, `.gitea/` and `.skillgate/` in a `CODEOWNERS` file, turn on branch protection with a required
review from the code owners, and give write access only to people you trust with the secrets. A pull request from a
fork cannot do this, because it never gets the secrets.

### Opt-in: `pull_request_target`, to gate fork pull requests too

If you want pull requests from forks gated, switch the trigger to `pull_request_target`. The workflow then comes from
the base branch, so a pull request cannot edit it, but the trade-off is real: the secrets are also present for a pull
request from a fork, anyone who can open a pull request can spend your eval tokens (at most 20 cases, twice, per changed
skill), and a bug in the gate's own parsing of the files would be reachable with the secrets present. Hold the secrets
in a GitHub environment with required reviewers and uncomment `environment: skill-gate` in the workflow, so a human
approves each run. The workflow header keeps the snippet:

```yaml
# on:
#   pull_request_target:
#     paths: ["skills/**", "evals/**", ".skillgate/**"]
```

Also add `ref: refs/pull/${{ github.event.pull_request.number }}/head` to the checkout (with this trigger the default
checkout is the base branch) and remove the fork guard. It is safe only while the pull request is treated as data, which
is how this workflow is written; do not add a step that runs, builds or installs anything from the checkout. Gitea
needs version 1.21 or newer for `pull_request_target`.

The first pull request that adds the gate runs no gate: the base commit does not have the files yet. Merge the
gate first, then open skill pull requests.

## Start a skills repository

Copy `integrations/skill-gate/template/` from the Commonbook repository into a new repository. It is Apache-2.0, so
you can use it in any repository. It contains:

- `skills/change-note/SKILL.md`, an example skill in a house format a model cannot guess;
- `evals/change-note.json`, its cases;
- `.github/workflows/skill-gate.yml` and `.gitea/workflows/skill-gate.yml`, the same workflow for both forges;
- `.skillgate/skillgate.py`, the gate itself, with `requirements.txt` + `requirements.in` (hash-pinned Python
  packages) and `package.json` + `package-lock.json` (the pinned `claude` CLI).

Merging a skill in that repository does not always put it in Commonbook. Commonbook lists it when the repository is in your sources and
`index_found` has `skill`, or when it is the shared repository in `COMMONBOOK_SHARE_REPO`.

## Eval cases

```json
{
  "min_pass": 0.8,
  "cases": [
    {
      "prompt": "Write a change note: we raised the Grafana memory limit to 1 GB. Ticket CN-0412.",
      "expect": { "regex": ["^CHANGE grafana:", "^ROLLBACK:", "^REF: CN-0412$"] }
    }
  ]
}
```

`expect` takes `contains`, `not_contains` (case-insensitive text) and `regex` (case-insensitive, per line; a repeated group that holds a
quantifier or an alternation is refused). `"allow_no_gain": true` is for a skill whose value is not in the answer itself, such as a
checklist the model already follows. It is ignored unless the workflow sets `SKILLGATE_ALLOW_NO_GAIN=1`.

## The secret for the eval

Add one repository secret:

- `ANTHROPIC_API_KEY`: the eval runs on the Claude API, paid per token; or
- `CLAUDE_CODE_OAUTH_TOKEN`: the eval runs on a Claude subscription. Run `claude setup-token` once and store the
  token as the secret. The workflow then installs the `claude` CLI and runs it with no settings, hooks, memory files
  or tools, in an empty folder, so only the skill and the case reach the model.

Without either, the eval is skipped and the report in the pull request says so. Locally the gate uses your
logged-in `claude`:

```sh
python3 .skillgate/skillgate.py change-note
```

## What it looks like

| Skill | Result | Eval (with / without) |
|---|---|---|
| `change-note` | pass | 100% / 0% of 3 |
| `capital-cities` | FAIL | 100% / 100% of 2 |

The second skill only told the model what it already knew, so it fails with *the skill adds nothing*.
