---
title: Claude Code
description: The installer, the search-before-you-build skill, the hint hook and its reuse signals.
---
One command connects Claude Code. It installs three things:

- the **`search-before-you-build` skill**, which tells the agent to call `find_existing` at the start of a task that
  touches tooling (`report_outcome` after the decision is optional);
- the **hint hook**, which puts the closest existing work into the agent's context on every task;
- the **MCP server** registration (user scope), when you give it a URL and a token file.

## What leaves your machine

Read this before you install the hook. It is the one part of Commonbook that sends text from your machine to the
server.

**What is sent, on every task prompt of four words or more:**

- the first 1000 characters of the prompt, with fenced code blocks removed, to `POST /hint`;
- your bearer token, which the server maps to the agent name (the token's name).

The hook does not look for secrets in that text. A password or key you paste into a prompt is sent and stored like
the rest of it.

For the reuse signals (`POST /signal`) it sends the hit's repository, kind and path, a 16-character sha256 prefix of
the session id, the tool family and the seconds since the hit was shown. Never the prompt, the tool's input or
output, file contents or the session id itself.

The skills scan (`commonbook_skills.py`, see [Which of my skills are not in Commonbook yet](#which-of-my-skills-are-not-in-commonbook-yet))
runs only when you start it. It then sends the `name` and `description` from the frontmatter of each local skill to
`POST /skills/compare`, plus the name of the skill's folder when that differs from the name, and nothing else: not
the body of a skill, not other files, not full paths. Run it with `--dry-run` first to see exactly what would be
sent. The server stores no text of that request: it keeps a count per agent and logs the agent name and the number
of skills.

**What the server keeps:** each `/hint` call is stored as a search: the time, the agent name with `:hook` added, the
prompt text as sent, the top hits and the time taken. Signals are stored without any text. Both are deleted after
`COMMONBOOK_SEARCH_RETENTION_DAYS` days, 30 by default. Anyone who can read your Postgres or a backup of it can read
the stored prompts (see [What is stored](../production/#what-is-stored)).

**How to turn it off or keep less:**

| You want | Do this |
|---|---|
| No hook at all | `COMMONBOOK_HINT=0` in the environment Claude Code starts with, or `install.sh --uninstall` |
| No prompt text sent, but the plain hint | install without `--url`, or delete `~/.claude/commonbook/hint.json`: without it the hook calls no server |
| Hints, but no reuse signals and no state file | `COMMONBOOK_HINT_SIGNALS=0` |
| Shorter retention on the server | `COMMONBOOK_SEARCH_RETENTION_DAYS=1` in `.env`; the sync deletes after each cycle. `0` keeps everything forever |

The hook reads these when it runs, so a change applies from the next prompt.

## Install

```sh
integrations/claude-code/install.sh --url https://commonbook.example.com/mcp --token-file ~/.commonbook.token
```

- It needs `jq` and `python3`, and runs from a normal terminal: `claude mcp add-json` refuses to run inside a
  Claude Code session.
- It writes to `${CLAUDE_CONFIG_DIR:-~/.claude}` and backs up `settings.json` first.
- `--url` should be `https://`. Plain `http://` is only accepted for `localhost`, `127.0.0.1` and `::1`, because the
  bearer token travels with every request. For another `http://` host, add `--allow-insecure-http` if you accept
  that the token crosses the network in clear text.
- It is safe to run twice. `--dry-run` shows what it would change, `--uninstall` removes it again.

The token never ends up on a command line or in Claude Code's config. The MCP server is registered with a
`headersHelper` that reads the token file each time Claude Code connects, so a rotated token is picked up without
running anything again. Keep the file where it is.

## What the hook does

The hook (`hooks/commonbook_hint.py`, Python 3.9 or newer, standard library only) never blocks and always exits 0.

- **Every task prompt** of four words or more: it asks the server's `/hint` endpoint (at most 2 seconds) and adds
  the closest existing tools, skills, scripts and docs to the agent's context, one quoted line each. Only hits with a
  similarity of at least 0.40 count, and each hit is shown once per session.
- **A build prompt** ("write a script that…") also gets a reminder to call `find_existing`. The hook does not ask
  the agent to call `report_outcome`; that tool stays available and is optional.
- **A new reusable file** (a script, a `SKILL.md`, or a file under `scripts/`, `tools/`, `bin/`, `skills/`,
  `hooks/` or `mcp/`) gets a reminder, once per file and at most three times per session. Temporary folders do not
  count.
- **No server or no answer:** one short plain hint per session, and the agent carries on.
- **After a `Read`, `Bash`, `Skill`, `WebFetch` or MCP call:** when the call clearly refers to a hit the hook showed
  earlier in this session, it reports that hit as used, once (see below). The installer registers this as a
  `PostToolUse` hook; run it again after an upgrade.

The hook sends the first 1000 characters of the prompt to `/hint` (see [What leaves your machine](#what-leaves-your-machine)).
The endpoint accepts at most 16 KiB of `application/json` and refuses requests that carry an `Origin` header (see
[HTTP endpoints](../../reference/mcp/#http-endpoints)).

Set `COMMONBOOK_HINT=0` to switch it off. More settings are in [Environment](../../reference/environment/).

## Which of my skills are not in Commonbook yet

The installer puts `commonbook_skills.py` next to the hook. It is not a hook: you run it yourself.

```sh
python3 ~/.claude/commonbook/hooks/commonbook_skills.py --dry-run   # shows what would be sent, sends nothing
python3 ~/.claude/commonbook/hooks/commonbook_skills.py             # asks the server and prints three groups
```

It reads the frontmatter of `~/.claude/skills/*/SKILL.md` (more folders with `--skills-dir DIR`) and asks the server
which of those skills the index already has:

| Group | Meaning |
|---|---|
| new | no indexed skill has this name, and none is close |
| similar | no indexed skill has this name, but the closest one has a cosine similarity of at least `COMMONBOOK_SKILL_SIMILAR_MIN_SIM` (default 0.75); it is shown with its link |
| indexed | an indexed skill has the same name, or the name of the skill's folder |

On a machine with only the MCP connection (no installer run), ask the agent which of your skills are not in
Commonbook yet: it uses the [`compare_skills`](../../reference/mcp/#compare_skills) tool, which does the same
comparison. There the agent decides what it sends, so there is no `--dry-run`; it is told to show you the names
and descriptions first and to wait for your OK.

"Indexed" means a skill with that name is in the index. Follow its link before you conclude it is yours: a common
name such as `deploy` can belong to another team's skill.

To keep a skill out of what is sent, pass `--exclude NAME` (repeatable; the skill's name or its folder name). An
excluded skill is listed as excluded and is not in the request.

A skill whose frontmatter cannot be read is listed as skipped with the reason. A description longer than 1000
characters is cut for the comparison, and the output says for which skills. `--json` prints one JSON object instead.
Nothing is uploaded or shared: the scan only reports. The body and the answer of the request are in
[HTTP endpoints](../../reference/mcp/#http-endpoints).

## Was the hit used?

Agents do not report their decisions reliably: on the reference install they made no `report_outcome` call in 180
searches. So the hook measures reuse on its own, and `report_outcome` is optional. Every hit it shows is reported
as `shown`. A later tool call counts as `used` only when it points at that hit without doubt:

- a local path that holds the repository name and then the hit's path, such as `~/repos/infra/scripts/backup.sh`
  for `scripts/backup.sh` in `infra` (a clone), or `skills/<name>/` for a skill (an installed copy);
- the hit's URL, or the same file under another view or branch on the same forge (`blob`, `raw`, `src`);
- the skill's name in the Skill tool, or the MCP server in an `mcp__<server>__…` tool name;
- a distinctive script name run as a command: `sensor-get.sh` counts, `backup.sh` and `docker-entrypoint.sh` do not.

A bare file name (`README.md`), the same path in another repository and the repository's own URL never count. A miss
costs one uncounted use; a false match would make the numbers lie.

### What is stored

| Where | What | How long |
|---|---|---|
| Your machine: `~/.claude/commonbook/state/<session>.json` (mode 600, folder 700) | per hit shown in the session: repository, kind, path, name, link, when it was shown, whether it was reported | at most 20 hits per session, each for 24 hours; files older than 24 hours are deleted |
| The server: `hint_signals` | `shown` or `used`, the token name, a 16-character sha256 prefix of the session id, repository, kind and path, and for `used` the tool family and the seconds since it was shown | `COMMONBOOK_SEARCH_RETENTION_DAYS` (default 30 days); pruned rows stay counted in `hint_signal_totals` |

The prompt, the tool's input and output, file contents and the session id itself are never sent with a signal; the
server refuses any other field. Each request waits at most 1.5 seconds, a failed one is retried once on a later use
and then dropped, and errors never reach the agent. Set `COMMONBOOK_HINT_SIGNALS=0` to switch the signals off and
keep the hints, or `COMMONBOOK_HINT_STATE_DIR` to move the state folder.

### Reading the numbers

`GET /metrics` has `commonbook_hint_hits_total{agent, event="shown"|"used"}`; divide the two `rate()`s for a
used/shown ratio per agent. A use only counts when it is unambiguous, so the ratio is a floor, not a total. This is
how you check, on your own team and your own work, whether agents reuse what Commonbook shows them. On the server, `commonbook-report` prints the last 7 days:

```sh
docker compose exec mcp commonbook-report            # shown, used and used/shown per agent, most used artifacts
docker compose exec mcp commonbook-report --days 30 --top 20 --json
```
