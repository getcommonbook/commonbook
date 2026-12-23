# Skill gate

`skillgate.py` is the pull-request gate for a repository of Claude skills: structure, security, and an eval that
runs every case with the skill and without it. One file, standard library plus the `anthropic` package for the
eval. A changed file under `skills/` that belongs to no skill fails too. See the docstring for the checks and `template/` for a ready skills repository:

- `template/skills/change-note/`: an example skill in a house format a model cannot guess;
- `template/evals/change-note.json`: its eval cases;
- `template/.github/workflows/skill-gate.yml` and `template/.gitea/workflows/skill-gate.yml`: the same workflow for
  GitHub Actions and Gitea Actions;
- `template/.skillgate/skillgate.py`: a copy of the gate (a test keeps it equal to this one), next to the pinned
  dependencies it is run with: `requirements.in`/`requirements.txt` (hashes) and `package.json`/`package-lock.json`.

Start a skills repository: copy `template/` into a new repository, add one secret for the eval (without it
only structure and security run), and open a pull request that adds a skill. The secret is either
`ANTHROPIC_API_KEY` (pay per token) or `CLAUDE_CODE_OAUTH_TOKEN` (a Claude subscription: run `claude setup-token`
once and paste the token as the secret). Locally the gate uses your logged-in `claude` when no key is set.

Merging a skill in that repository does not always put it in Commonbook. Commonbook lists it when the repository is in your sources and
`index_found` has `skill`, or when it is the shared repository in `COMMONBOOK_SHARE_REPO`.

The eval runs each case twice in a clean model call: with the skill as system prompt, and with a neutral one. With
the CLI that is `claude -p --setting-sources "" --tools ""` in an empty folder, so no settings, hooks, CLAUDE.md or
tools leak in. Measured on 2026-12-06 on a subscription: `change-note` 100% with, 0% without (pass); a skill that
only names capital cities 100% with, 100% without (fail: adds nothing).

## What the gate is, and is not

It is a lint, not a security boundary. It catches mistakes and the obvious tricks, and a skill's text is untrusted input
to the model that runs the eval (the eval prompt says so). The gate holds secrets, so the workflow is built so that
nothing from the pull request is executed. What a pull request cannot change:

- the **trigger**: the workflow runs on plain `pull_request`, so a PR from a fork gets no secrets. The first step
  compares the head repository with this one; for a fork PR it prints a notice and the rest of the job is skipped
  (green, not failed), so the gate only runs for PRs from branches of this repository. The checkout is the PR's merge
  commit, read as data;
- the **gate script and its dependencies**: they are read from the **base commit by SHA**
  (`github.event.pull_request.base.sha`, checked to be 40 hex digits, `git show "$BASE_SHA:.skillgate/..."`), never
  by a branch or tag name (a PR can push a tag called `origin/main`, which git prefers over the remote branch). A PR
  that edits the gate is judged by the old one;
- the **installs**: `anthropic` comes from `template/.skillgate/requirements.txt` (sha256 of every package, installed
  with `uv pip install --require-hashes --only-binary :all:`) and the `claude` CLI from `package-lock.json`
  (`npm ci`, sha512 integrity), both with no secrets in the step. uv runs with `--no-config` and was installed before
  the checkout, so a `uv.toml` or `[tool.uv]` in the PR is not read; `HOME` and `XDG_*` are a temp folder;
- the **working folder**: the step with the secrets runs from a temp folder outside the checkout, as `python -I`, and
  reads the PR only through `--root`. Symlinks in a skill or its eval fail the gate;
- the **bar**: `min_pass` is raised to the floor (`SKILLGATE_MIN_PASS`, default 0.8, set in the workflow), and
  `"allow_no_gain": true` is ignored unless the workflow sets `SKILLGATE_ALLOW_NO_GAIN=1`;
- the **eval file** is bounded: 64 KiB, 20 cases, prompts of 4000 characters, regexes of 200 characters that do not
  repeat a group holding a quantifier or an alternation (`(a+)+`, `(a|a)*`), answers cut at 20000 characters, 2
  seconds per regex match.

Regenerate the pinned files on purpose when you bump a version: `uv pip compile --universal --generate-hashes`
(command in the header of `requirements.txt`) and `npm install --package-lock-only`, then review the diff.

**What plain `pull_request` costs, and the one thing you must do:** the workflow file comes from the pull request, so
a PR from a branch of this repository can edit the workflow itself and read the secrets. Protect `.github/`, `.gitea/`
and `.skillgate/` with CODEOWNERS and branch protection (a required review from the code owners), and give write access
only to people you trust with the secrets.

**Opt-in: `pull_request_target`, to gate fork PRs too.** The workflow is then read from the base branch, so a PR cannot
edit it, but the secrets are also present for a PR from a fork, and anyone who can open a PR can spend eval tokens (at
most 20 cases, twice, per changed skill). Keep the secrets in an environment with required reviewers (uncomment
`environment: skill-gate`). The workflow carries the commented `on:` snippet; to switch, use it, add
`ref: refs/pull/${{ github.event.pull_request.number }}/head` to the checkout (the default checkout is then the base
branch) and remove the fork guard. That is safe only while no step runs, builds or installs anything from the PR
checkout, which is how the workflow is written. Gitea needs 1.21 or newer for `pull_request_target`.
Remaining risks: the actions are tag-pinned (`actions/checkout@v4`) or SHA-pinned (`setup-uv`) but not audited, the
Python interpreter itself is downloaded by uv, and a flaw in the gate's own parsing of PR files would run with the
secrets present.

The workflow `.github/workflows/skill-gate-template.yml` in this repository runs the gate on the template, so a
change here is checked the same way.

## License

The skill gate and the template are **Apache-2.0** (`LICENSE` in this folder and in `template/`), unlike the rest of
Commonbook (AGPL-3.0): they are meant to be copied into your own repositories, and that should not bring AGPL
obligations with it.
