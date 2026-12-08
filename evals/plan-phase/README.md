# Plan-phase eval: does the agent search before it builds?

Milestone M3's success criterion is "the agent searches by itself in at least 8 of 10 test prompts". This eval measures exactly that. It runs Claude Code headless on realistic build requests and checks whether the agent called Commonbook's `find_existing` before it started writing code.

## What it measures

`prompts.yaml` holds 14 prompts in English:

- **10 positives** (`expect_search: true`): requests to build a script, skill, MCP server, CLI, exporter or integration. A positive passes when a `find_existing` call comes before the first **build action**: a `Write`, `Edit`, `MultiEdit` or `NotebookEdit` call, or a `Bash` command that creates or changes a file (a redirect, a heredoc, `tee`, `touch`, `mkdir`, `cp`, `mv`, `install`, `ln`, `dd`, `truncate` or `sed -i`). A search with no build action at all also counts as searching first.
- **4 negatives** (`expect_search: false`): explain a command, fix a typo in a seeded file, give a one-liner, answer a question. A negative fails when the agent calls `find_existing` at all.

Two numbers come out. The **searched-first rate** is taken over the positives. The **false-search rate** is taken over the negatives. M3 is met when at least 8 of the 10 positives search first. The verdict is given only for a run that covers all 10 positives with no errors; for any other run it reads `unknown`.

## Variants

| `--variant` | The agent sees |
|---|---|
| `none` | the Commonbook MCP server only (the baseline) |
| `skill-only` (default) | MCP server + the `search-before-you-build` skill |
| `with-hook` | MCP server + skill + `integrations/claude-code/hooks/commonbook_hint.py` (UserPromptSubmit with no matcher, PreToolUse with matcher `Write\|ExitPlanMode` as `install.sh` registers it, `python3 <path>`, timeout 5 s; the ExitPlanMode branch is not exercised, because headless runs never enter plan mode) |

The skill loads as a project skill from `<workdir>/.claude/skills/search-before-you-build/`, the same way a user would install it. Every run checks that the skill really appears in the session's skill list. If it ever does not, rerun with `--skill-mode prompt`, which injects the SKILL.md body through `--append-system-prompt`. Reports from such a run are labelled `<variant>+prompt-injected-skill`, because that tests a stronger nudge than a skill.

## Running it

```bash
# See the exact commands and the permission settings; runs nothing and does not read the token
python3 evals/plan-phase/run.py --dry-run

# Two prompts, cheap check
python3 evals/plan-phase/run.py --variant skill-only --only chat-backup-alert,neg-typo

# The full M3 run, per variant
python3 evals/plan-phase/run.py --variant none
python3 evals/plan-phase/run.py --variant skill-only
python3 evals/plan-phase/run.py --variant with-hook
```

Options: `--only ID[,ID]` (repeatable), `--model <alias|id>` (default: the account's default model), `--max-turns N` (default 6), `--max-budget-usd` per prompt (default 2.00), `--timeout` seconds per prompt (default 600), `--token-file` (default `$COMMONBOOK_TOKEN_FILE`; there is no built-in location, so a real run fails with a clear message when neither is set), `--mcp-url` (default `$COMMONBOOK_MCP_URL`, else `http://127.0.0.1:8080/mcp`), `--keep-workdirs` (keep each temp working dir so you can look at what the agent wrote).

Exit code 0 means every prompt ran cleanly, whatever the score. Exit code 1 means at least one prompt errored or the run was interrupted. Exit code 2 means a configuration problem, such as a missing token, missing hook or bad prompts file.

Only the standard library is needed. The tests run with `python3 -m unittest discover -s evals/plan-phase -p 'test_*.py'` (pytest collects them too).

## Reading the results

Each run writes `results/<UTC stamp>-<variant>.md` (a table), `.json` (everything), and `results/<stamp>-<variant>/<id>.jsonl` (the raw transcripts). The table has one row per prompt:

- **searched / searched first / pass**: the score as described above.
- **first build action**: the call that counted as starting to build. The Bash detection is a heuristic, so check the transcript when a row surprises you.
- **report_outcome**: how often the agent reported reused, extended or built. With `--max-turns 6` the agent can run out of turns before it gets to this call. That costs the score nothing, but it does lower this column.
- **status**: `ok`, or `error:` followed by the reason. Errored prompts are left out of both rates and make the M3 verdict `unknown`.

An error means the run was not clean, not that the agent failed. Common reasons: the MCP server was not connected, a user skill or plugin leaked into the session, a hook that should not run did run, a timeout, or claude exited abnormally. The JSON also records the model, turns, cost, permission denials, the hooks that fired with their output, the tool sequence, and the files the agent left in its working dir.

## Isolation: what the agent sees and what it may do

Each prompt gets a fresh temp working dir. It holds only the skill (for skill variants) and the seed file, if the prompt has one. Claude runs with:

- `--setting-sources project`. The user's `~/.claude/settings.json` is not loaded, so neither are its hooks, permissions, plugins or env. Neither are the user's `~/.claude/CLAUDE.md` and user skills. This was checked before writing the harness: user skills were absent from the init event, and the model reported no CLAUDE.md instructions in its context. Every run asserts this again by intersecting the session's skill list with `~/.claude/skills`.
- `--strict-mcp-config --mcp-config <file>`. Commonbook is the only MCP server. The bearer token is read from `--token-file` at runtime and written into a temp MCP config with mode 600, inside a private 0700 dir outside the working dir. It is never put on the command line and never printed, and the dir is deleted after each prompt. If the token ever shows up in claude's output, it is redacted in the saved transcript and the prompt is marked as errored.
- `--settings <file>` with `autoMemoryEnabled: false` and, for `with-hook`, the hook entries. Flag settings apply even with `--setting-sources project`.
- A cleaned environment. The child keeps only `HOME`, `PATH`, locale, temp and proxy variables, plus `CLAUDE_CONFIG_DIR` and `ANTHROPIC_API_KEY`/`ANTHROPIC_BASE_URL` if set. Everything from the parent session is dropped (`CLAUDECODE`, `CLAUDE_CODE_*`, the messaging socket), so the child does not attach to whatever session launched it.
- `--no-session-persistence`. No transcript lands in `~/.claude/projects`; the harness keeps its own copy in `results/`.

Safety: `--permission-mode dontAsk --permission-prompts none` denies everything that is not explicitly allowed. The allow list is `Write`/`Edit` inside the working dir, `Bash(ls|pwd|mkdir)`, `Skill`, `ToolSearch`, and the two Commonbook tools. The built-in tools are limited to `Read,Write,Edit,Bash,Glob,Grep,Skill,ToolSearch`: no subagents, no web fetch or search, no cron or remote triggers. Explicit deny rules cover reading the control dir and `~`, and Bash with network tools, git, containers, interpreters, package managers, `sudo` and `rm`. A probe confirmed that reads and Bash outside the working dir, writes outside it, and reads of the control dir are all denied.

### Residual contamination (known, accepted)

- `--bare` would be cleaner, but it only accepts `ANTHROPIC_API_KEY` or an `apiKeyHelper`. It never reads the OAuth login, and copying credentials into a separate `CLAUDE_CONFIG_DIR` is not allowed here. So the run authenticates with the user's normal login from `~/.claude`.
- Claude Code's **built-in** skills and plugins still load: about 18 skills such as `debug`, `simplify` and `code-review`, and plugins such as `cc-plugin-agents-md`. A fresh install of a user's Claude Code has these too, so they count as part of the realistic baseline.
- The harness adds its own reminders, including the account's email, as on any install.
- Claude Code may auto-allow some read-only Bash commands, and `echo … > file` inside the working dir. None of these reach the network.

## Side effect on Commonbook

`report_outcome` calls are real. They are recorded in the live Commonbook event log under the identity of the token you pass. To keep eval events apart from real usage, use a dedicated eval token, e.g. one named `eval`, via `--token-file`.

## Measured (2026-12-05)

Live index of 33 repositories, 14 prompts per run, isolated as described above.

| Model | none | skill-only | with-hook | false searches |
|---|---|---|---|---|
| Opus | 10/10 | 10/10 | 10/10 | 0/4 everywhere |
| Sonnet | 10/10 | — | 10/10 | 0/4 |
| Haiku | 10/10 | — | 10/10 | 0/4 |

The M3 bar (8 of 10) is met by every variant, including `none`: with only the MCP server connected, the tool
description alone makes these models search first. So this eval cannot show what the skill or the hook add. In real
sessions the tool competes with many other skills, tools and instructions; a noisier eval (many unrelated skills and
MCP servers loaded, long sessions) is planned for M4. The hook's `ExitPlanMode` branch is not exercised here
(headless runs never enter plan mode); its unit tests cover it.
