# Skills repository (Commonbook template)

Merging a skill here does not always put it in Commonbook. Commonbook lists it when this repository is in your sources and
`index_found` has `skill`, or when this is the shared repository in `COMMONBOOK_SHARE_REPO`.

Every skill is a folder `skills/<name>/` with a `SKILL.md`, and has its eval in `evals/<name>.json`.
A pull request that changes a skill runs the skill gate (`.skillgate/skillgate.py`):

1. **Structure:** frontmatter with `name` (equal to the folder) and a `description` of 20 to 1024 characters.
2. **Security:** no secrets, pipe-to-shell, destructive commands, hidden unicode or prompt-injection text, in any file
   of the skill. A file under `skills/` that belongs to no skill fails.
3. **Eval:** every case runs with the skill and without it. The skill passes at `min_pass` (default 80%) and only
   when it does better than no skill (`"allow_no_gain": true` turns that off, but only if the workflow allows it).

The eval needs one repository secret: `ANTHROPIC_API_KEY`, or `CLAUDE_CODE_OAUTH_TOKEN` for a Claude subscription
(`claude setup-token`). Without either the eval is skipped and the report says so.
Run it locally with your logged-in `claude`: `python3 .skillgate/skillgate.py change-note`.

The gate is a lint, not a security boundary, and it holds your secrets, so nothing from a pull request is executed.
The workflow runs on plain `pull_request`, so a PR from a fork gets no secrets: the first step prints a notice and the
rest of the job is skipped (green, not failed). The gate only runs for PRs from branches of this repository. The gate script, `requirements.txt` (sha256 of every Python package) and `package-lock.json` (the pinned
`claude` CLI) are read from the base commit by SHA, installed with the hashes checked and no secrets, and the gate
runs with the secrets from a temp folder outside the checkout (`python -I`, uv with `--no-config`, a temp `HOME`). So
a PR cannot change the gate that judges it, `min_pass` never goes below the workflow's `SKILLGATE_MIN_PASS` (0.8), and
`allow_no_gain` only counts when the workflow sets `SKILLGATE_ALLOW_NO_GAIN: "1"`. An eval file is limited to 64 KiB,
20 cases, 4000 characters per prompt and regexes of 200 characters that do not repeat a group holding a quantifier or
an alternation; symlinks in a skill fail the gate. Merge the gate files first: a PR runs the gate that the base
branch already has.

**Protect the workflow.** With plain `pull_request` the workflow file comes from the PR, so a PR from a branch of this
repository could edit it and read the secrets. Protect `.github/`, `.gitea/` and `.skillgate/` with CODEOWNERS and
branch protection (a required review from the code owners).

**Opt-in for fork PRs: `pull_request_target`.** The workflow is then read from the base branch, but the secrets are also
present for a PR from a fork and anyone who can open a PR can spend your eval tokens. Keep the secrets in an environment
with required reviewers and uncomment `environment: skill-gate`. The commented `on:` snippet and the steps to switch
(a `ref:` on the checkout, no fork guard) are in the workflow header. Never add a step that runs, builds or installs
anything from the checkout, with either trigger.
Bump the pinned versions on purpose: `uv pip compile` (command in `requirements.txt`) and `npm install --package-lock-only`.

Eval case format:

```json
{"min_pass": 0.8, "cases": [{"prompt": "…", "expect": {"contains": ["…"], "not_contains": ["…"], "regex": ["…"]}}]}
```
