<p><img src="assets/brand/lockup.svg" alt="commonbook" width="360"></p>

# Commonbook

**Commonbook is an open-source developer portal for AI agents. Its first job: show your coding agent what your teams already have, before it builds.**

*See what your org already built, and who to ask.*

Every engineer now has a small army of agents, and each one only sees what its owner has tried or built. Teams end up reinventing the same skills, MCP servers and scripts. Commonbook lets an agent search what your organisation shares *before* it starts building, so it can reuse what fits, extend it with the owner, or build its own knowing what exists. Commonbook is designed to make reuse the easy path. It also counts how often the hits it shows are used, so your team can check on its own work whether that happens.

## What it does

- **`find_existing`**: an MCP tool that searches the skills and MCP servers an administrator approved, and what is found in your git repositories if you [switch that on](docs-site/src/content/docs/guides/configure.md#what-the-index-takes), and shows owner, version and how recently it changed per hit. Hits below a relevance floor (cosine similarity 0.40, `COMMONBOOK_FIND_MIN_SIM`) are left out; when nothing passes, it says so with the best score.
- **Sharing**: an agent proposes a skill or an MCP server from someone's own machine, an administrator approves it on the `/admin` page, which names the scripts in it and what an MCP server connects to, and other agents can use it. See [Share skills](docs-site/src/content/docs/guides/share-skills.md).
- **MCP registry**: programs that read an MCP registry, such as GitHub Copilot in VS Code, can list the approved MCP servers. Off until you switch it on. See [your own MCP registry](docs-site/src/content/docs/guides/mcp-registry.md).
- **Portal**: `/portal`, the same knowledge for people in a browser: search with the same relevance floor, a sentence to copy to your assistant per shared item, help for new colleagues, news, and guidelines to confirm. Optional. See [the portal](docs-site/src/content/docs/guides/portal.md).
- **Skills as code**: a skill is a folder in git. A pull request runs the [skill gate](integrations/skill-gate/README.md) first: structure, a security check, and an eval with and without the skill. `integrations/skill-gate/template/` is a ready skills repository for GitHub and Gitea. Commonbook lists the merged skills when `index_found` has `skill`, or when it is your shared repository.
- **Documentation site**: `docs-site/` (Astro Starlight, with search), published to GitHub Pages: install, configuration, the skill gate and the FAQ.

Scope is Claude (Claude Code, Claude.ai org skills, Agent SDK).

## Status

**Hobby project. Best effort. No SLA.**

Commonbook is built in spare time. Expect gaps, breaking changes and slow replies. Weeks without activity can happen. The project is free and non-commercial.

## Quick start

This runs the index and the search from a checkout. It needs [uv](https://docs.astral.sh/uv/)
and Python 3.14 (uv fetches it). It also needs a Postgres with pgvector that this machine can reach: the one in
`compose.yaml` is not reachable from the host. Set `COMMONBOOK_DSN` and `PGPASSWORD` for your database, and replace the
example sources in `repos.yaml` with your own. For a full install with Docker Compose, which brings its own database, see
[Install](https://getcommonbook.github.io/commonbook/start/install/).

```sh
uv sync --extra server                       # Python 3.14 environment from uv.lock
cp repos.example.yaml repos.yaml             # which forges and repositories to read; for a first look, set index_found: [skill, mcp]
export GITEA_TOKEN=...                       # read-only token, see .env.example
uv run commonbook-index -c repos.yaml        # read the approved items, and the kinds in index_found
uv run commonbook-load                       # embed them and load them into Postgres
uv run commonbook-search "parse a pdf invoice"
```

Forge URLs in `repos.yaml` must be `https://`; set `allow_http: true` on a source to accept plain `http://` for that source only. Symlinks in repositories are ignored (checkouts use `core.symlinks=false`). After upgrading from an older version the first sync does a one-time full reindex, see [CHANGELOG.md](CHANGELOG.md).

### Connect Claude Code

**Privacy first.** With the hook on, the first 1000 characters of each task prompt (fenced code blocks removed) go to your Commonbook server, together with your token (which names the agent), the least similarity a hit needs and the version of the hook. The server stores them as a search for `COMMONBOOK_SEARCH_RETENTION_DAYS` days (default 30, `0` keeps them forever). The hook does not scan for secrets. The reuse signals carry no prompt text: only the hit's repo, kind and path, a hashed session id, the tool family and a time, or the name of a shared skill of which an installed copy was started. Turn it off with `COMMONBOOK_HINT=0` (or `install.sh --uninstall`); skip the prompt text but keep the plain hint by installing without `--url`; drop the signals with `COMMONBOOK_HINT_SIGNALS=0`. Details: [What leaves your machine](docs-site/src/content/docs/guides/claude-code.md#what-leaves-your-machine).

**Adding only the MCP server** (`claude mcp add`, `.mcp.json`) gives the agent the tools, but no hook and no skill: no hints and no reminders. Use the installer to get all three.

One command installs the `search-before-you-build` skill, a small hint hook and, if you give it a URL and a token file, the MCP server (user scope). Needs `jq` and `python3`. It is safe to run twice, also with another `--url` to move to another server; `--dry-run` shows what would change and `--uninstall` removes it again.

```sh
integrations/claude-code/install.sh --url https://commonbook.example/mcp --token-file ~/.commonbook.token
```

It writes to `${CLAUDE_CONFIG_DIR:-~/.claude}` and backs up `settings.json` before touching it (a symlinked `settings.json` is written through, not replaced). The token is never printed and never put on a command line or into Claude Code's config: the MCP server is registered with a `headersHelper` that reads the token file each time Claude Code connects, so the file has to stay where it is (a rotated token is picked up without re-running anything). Run the installer from a normal terminal: `claude mcp add-json` refuses to run inside a Claude Code session. `--uninstall` removes the MCP server only if this installer added it.

`--url` should be `https://`: plain `http://` is only accepted for `localhost`, `127.0.0.1` and `::1`, unless you pass `--allow-insecure-http` (the token then crosses the network in clear text).

LifeOS generates `settings.json` at every start, and some versions drop the hooks that way. The installer recognises that and says what to do: see [With LifeOS](docs-site/src/content/docs/guides/claude-code.md#with-lifeos).

With `--url` the installer also writes `~/.claude/commonbook/hint.json` (mode 600): the hint URL (`/hint` in place of `/mcp`) and the path of the token file, never the token itself.

### What the hook does

The hook (`hooks/commonbook_hint.py`, Python 3.9+, stdlib only) never blocks and always exits 0.

- **Every task prompt** (four words or more, not a slash command): it asks the server's `POST /hint` (at most 2 s in total) and puts the closest skills, MCP servers and other indexed work into the agent's context, as one quoted line each. Only hits with a cosine similarity of at least 0.40 (`COMMONBOOK_HINT_MIN_SIM`) count, and each hit is shown once per session. This keeps working after the agent has called `find_existing`: every new task in the session gets what exists for it. A prompt that asks for no new work gets nothing, and items from test and attachment folders are left out: see [When you get no hint](docs-site/src/content/docs/guides/claude-code.md#when-you-get-no-hint).
- **A build prompt** ("write a script that…", "maak een skill voor…", "I'm thinking about a product owner agent") also gets a reminder to call `find_existing`. The hook does not ask the agent to call `report_outcome`; that tool stays, optional.
- **A new reusable file** (Write, or a shell `>`, `>>`, `tee`, `cp`, `mv` or `install` that creates a script, a `SKILL.md`, an agent in `.claude/agents/` or a file under `scripts/`, `tools/`, `bin/`, `skills/`, `hooks/` or `mcp/`) gets a reminder, once per file. One `find_existing` call covers one new component, such as a skill folder or an agent: the next one gets a reminder again, unless the agent searched again. After three reminders in a row without a call the hook is quiet until the next call ([details](docs-site/src/content/docs/guides/claude-code.md#when-a-new-file-gets-a-reminder)). Files under temp folders (`COMMONBOOK_HINT_TEMP_ROOTS`, by default `/tmp`, `$TMPDIR` and the like) and scratchpads never count, nor do redirects inside quotes (`ssh host 'cat > x'`) or paths the shell decides at run time.
- **No server, no answer or no `hint.json`**: a short plain hint, once per session.
- **After a tool call** (`PostToolUse` on the file tools, `Bash`, `Skill`, `WebFetch` and MCP tools): when the call refers to a hit the hook showed earlier in the session, it tells the server once that the hit was used (see below).
- **At the end of a turn** (`Stop`): when a new skill appeared in `~/.claude/skills` or the session made an agent or a skill inside a project, and every 7 days for all skills that are not in Commonbook yet, the agent asks which may be shared. "Never ask again" puts a skill on a skip list (`commonbook_skills.py --skip NAME`, undo with `--unskip`). The hook itself sends nothing for this; the scan, which the agent runs as a command, sends names and descriptions. `COMMONBOOK_HINT_SCAN_DAYS=0` stops the periodic scan, `COMMONBOOK_HINT_SHARE=0` both.

`COMMONBOOK_HINT=0` switches it off. `COMMONBOOK_HINT_CONFIG` points at another `hint.json`.

### Was it used? Reuse signals and `commonbook-report`

Agents do not report their decisions reliably (on the reference install: no `report_outcome` call in 180 searches), so the hook measures reuse itself, and this is how a team checks it for itself. It remembers the hits it showed in `~/.claude/commonbook/state/<session>.json` (mode 600 in a mode 700 folder, at most 20 hits, each for 24 hours; older files are deleted) and reports them to `POST /signal` as `shown`. A later tool call counts as `used` only when it refers to one of them unambiguously: a local path with the repository name followed by the hit's path (`…/infra/scripts/backup.sh`), the hit's URL or another view of the same file on the forge, the skill's name in the Skill tool, typed as `/name` or in `get_skill`, `skills/<name>/` on disk, the MCP server in an `mcp__<server>__` tool name, or a distinctive script name run as a command (`sensor-get.sh`, not `backup.sh`). A bare `README.md` never counts, and neither does text that only mentions a hit.

What goes to the server is the hit's repo, kind and path, a 16-character sha256 prefix of the session id, the tool family (`read`, `bash`, `skill`, `webfetch`, `mcp`, or `other` for edits and searches in files) and the seconds since the hit was shown. When an installed copy of a shared skill is started, only the folder name of that shared skill goes to the server. Never the prompt, the tool input or its output. Each request takes at most 1.5 s and every error is ignored. `COMMONBOOK_HINT_SIGNALS=0` switches the signals off and keeps the hints; `COMMONBOOK_HINT_STATE_DIR` moves the state folder.

`/metrics` counts both as `commonbook_hint_hits_total{agent, event}` (so a dashboard can show `used / shown`), and `commonbook-report` prints the last 7 days per agent with the most used artifacts and how many hints the server held back (`--days`, `--top`, `--json`). `used` means that the agent touched the item after it was shown, not that the hint was the reason. The server also counts how often agents fetch a shared item (`commonbook_fetches_total{agent, kind}`) and start an installed copy of a shared skill (`commonbook_starts_total{agent, kind}`).

### Checking the search: `commonbook-eval` and `GET /metrics`

`commonbook-eval --gold <tasks.tsv>` scores the search against your own gold set of tasks: recall, MRR, the share the
hook actually shows, and false alarms. With `--min-recall5` it is a gate before a deploy. `commonbook-sync --gold`
runs it after every change to the index and at least daily, and `GET /metrics` (Prometheus text, no token unless
`COMMONBOOK_METRICS_TOKEN_REQUIRED=1`, only counts and scores) exposes the latest run next to the searches and outcomes per agent. `/metrics` names your agents and counts what each does: when the server is reachable beyond localhost, set `COMMONBOOK_METRICS_TOKEN_REQUIRED=1` or block the path at the proxy. See
[evals/retrieval](evals/retrieval/README.md).

### Which of my skills are not in Commonbook yet

The installer also puts `commonbook_skills.py` next to the hook (`~/.claude/commonbook/hooks/`, Python 3.9+, stdlib only). The hook has the agent run it every 7 days, and you can run it yourself.

```sh
python3 ~/.claude/commonbook/hooks/commonbook_skills.py --dry-run   # shows what would be sent, sends nothing
python3 ~/.claude/commonbook/hooks/commonbook_skills.py             # asks the server and prints three groups
```

It reads the frontmatter of `~/.claude/skills/*/SKILL.md` (more folders with `--skills-dir`) and sends the `name` and `description` of each skill to `POST /skills/compare`, at most 50 per request, plus the name of the skill's folder when that differs from the name (the indexer names a skill after its folder when it cannot read the frontmatter). Nothing else leaves the machine: not the body of a skill, not other files, not full paths. The answer sorts your skills into **new** (not in the index), **similar** (the closest indexed skill has a cosine similarity of at least `COMMONBOOK_SKILL_SIMILAR_MIN_SIM`, default 0.75) and **indexed** (a skill with the same name is there). The server stores no text of this request, only a count per agent. `--exclude NAME` (repeatable) keeps a skill out of what is sent. `--json` gives the same as one JSON object. Nothing is uploaded or shared: this only reports. For a skill that is also in the shared skills, it says whether your copy [differs from the shared version](docs-site/src/content/docs/guides/claude-code.md#does-my-copy-differ-from-the-shared-version); that comparison is made on your machine. The `search-before-you-build` skill that the installer places is left out.

Without the installer, on a machine that has only the MCP connection, the `compare_skills` tool does the same comparison: ask the agent which of your skills are not in Commonbook yet. The agent then reads the frontmatter and sends the names and descriptions itself, so there is no `--dry-run`; the tool tells it to show them to you first and to wait for your OK.

A skill that is not in the index can be shared with the `share_skill` tool. The user needs no repository, token or git: the agent collects the `SKILL.md` and the other text files of the skill folder, removes private details from all of them, shows the user every file and waits for their OK. Only then does it send them, and the server checks every file again for secrets and private details. An administrator approves or rejects each proposal on Commonbook's `/admin` page, optionally with a first judgement from an AI model, and other agents fetch an approved skill with `get_skill`. MCP servers go the same way with `share_mcp` and `get_mcp`: what is shared is a description (`MCP.md`) and, if you have them, the connection details (`server.json`), never the code. The administrator sets this up once (Gitea only for now); see [Share skills](docs-site/src/content/docs/guides/share-skills.md).

### `POST /hint` and `POST /signal`

The hook's endpoint, behind the same bearer tokens as `/mcp`: `{"intent": "...", "k": 1..5}`, with an optional `min_sim` (the lowest similarity a hit needs) and `hook` (the version of the hook), returns `{"notice", "hits": [{"kind", "name", "repo", "path", "web_url", "summary", "sim", "copies"}]}`. Each call is logged in the `searches` table with agent `<name>:hook`, next to the agents' own `find_existing` calls. The body is limited to 16 KiB and must be `application/json`; a request with an `Origin` header is refused (no browser uses this route). Search texts stay in your own Postgres and are deleted after `COMMONBOOK_SEARCH_RETENTION_DAYS` days (default 30, `0` keeps them; deleted searches stay counted in `/metrics`).

`POST /signal` takes the hook's reuse signals: `{"event": "shown"|"used", "session": "<16 hex>", "via": "read|bash|skill|webfetch|mcp|other" (used only), "hits": [{"repo", "kind", "path", "seconds" (used only)}]}` with 1 to 5 hits, and answers `{"recorded": n}` (0 for a repeat). Same token, limits and Origin rule as `/hint`; any other field is refused with 400. The start of an installed copy of a shared skill is `{"event": "started", "skill": "<folder name>"}`; it is counted per day in `item_counts`, and only when the shared repository has that skill. The other signals are stored once per event, session and hit in `hint_signals`, with the token name as agent, and follow the same retention. See [SECURITY.md](SECURITY.md) for what a token can see and for the prompt-injection limits of indexed text.

## Related projects

- [lifeos-container](https://github.com/basjes1977/lifeos-container) runs Claude Code with LifeOS in a Docker container
  you reach over ssh. Its [add-on guide](https://github.com/basjes1977/lifeos-container/blob/main/docs/ADD-ONS.md#commonbook)
  connects that container to a Commonbook server as a client (`jq` and `python3` come from a container feature, no
  sudo); measured on Linux amd64, where `find_existing` from inside the container returned an indexed repository.

## License

[AGPL-3.0](LICENSE). If you run a modified version as a network service, you must offer its source to the users of that service.

## Contributing

Contributions are welcome: issues, docs, code. See [CONTRIBUTING.md](CONTRIBUTING.md).

Before your first pull request is merged you must sign the **Contributor License Agreement (CLA)**. A bot (CLA Assistant) comments on your pull request with a link; it takes about a minute. You keep your copyright. The CLA gives the maintainer the right to distribute your contribution under the project license and, if the project ever needs it, under other terms.

By taking part you agree to follow the [Code of Conduct](CODE_OF_CONDUCT.md). Security issues: see [SECURITY.md](SECURITY.md), not a public issue.

## Support

The project offers community support only (issues, best effort). Details are in [SUPPORT.md](SUPPORT.md).

## Support the project

Donations go through Buy Me a Coffee: https://buymeacoffee.com/basjes.

A donation does not buy support, priority on issues or influence on the roadmap. It helps cover project costs and is much appreciated.
