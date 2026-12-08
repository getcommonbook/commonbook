<p><img src="assets/brand/lockup.svg" alt="commonbook" width="360"></p>

# Commonbook

**Commonbook is an open-source developer portal for AI agents. Its first job: show your coding agent what your teams already have, before it builds.**

*See what your org already built, and who to ask.*

Every engineer now has a small army of agents, and each one only sees what its owner has tried or built. Teams end up reinventing the same skills, scripts, tools and docs. Commonbook lets an agent search what already exists in your organisation *before* it starts building. It then reuses it, extends it with the owner, or builds its own with a stated reason.

## What it does

- **`find_existing`**: an MCP tool that searches an index of your git repositories (skills, MCP servers, scripts and CLIs with a README, docs) and shows owner, version and how recently it changed per hit.
- **Skills as code**: a skill is a folder in git. A pull request runs the [skill gate](integrations/skill-gate/README.md) first: structure, a security check, and an eval with and without the skill. `integrations/skill-gate/template/` is a ready skills repository for GitHub and Gitea.
- **Documentation site**: `docs-site/` (Astro Starlight, with search), published to GitHub Pages: install, configuration, the skill gate and the FAQ.

Scope is Claude (Claude Code, Claude.ai org skills, Agent SDK).

## Status

**Hobby project. Best effort. No SLA.**

Commonbook is built in spare time. Expect gaps, breaking changes and slow replies. Weeks without activity can happen. The project is free and non-commercial.

## Quick start

Early work in progress: indexing, search, the MCP server and the Claude Code hook run. Needs [uv](https://docs.astral.sh/uv/)
and Python 3.14 (uv fetches it), plus Postgres with pgvector (`compose.yaml`). For a full install with Docker Compose,
see the documentation site (`docs-site/`, page *Install*).

```sh
uv sync --extra server                       # Python 3.14 environment from uv.lock
cp repos.example.yaml repos.yaml             # which forges and repositories to index
export GITEA_TOKEN=...                       # read-only token, see .env.example
uv run commonbook-index -c repos.yaml        # find skills, MCP servers, tools and docs
uv run commonbook-load                       # embed them and load them into Postgres
uv run commonbook-search "parse a pdf invoice"
```

Forge URLs in `repos.yaml` must be `https://`; set `allow_http: true` on a source to accept plain `http://` for that source only. Symlinks in repositories are ignored (checkouts use `core.symlinks=false`). After upgrading from an older version the first sync does a one-time full reindex, see [CHANGELOG.md](CHANGELOG.md).

### Connect Claude Code

One command installs the `search-before-you-build` skill, a small hint hook and, if you give it a URL and a token file, the MCP server (user scope). Needs `jq` and `python3`. It is safe to run twice; `--dry-run` shows what would change and `--uninstall` removes it again.

```sh
integrations/claude-code/install.sh --url https://commonbook.example/mcp --token-file ~/.commonbook.token
```

It writes to `${CLAUDE_CONFIG_DIR:-~/.claude}` and backs up `settings.json` before touching it (a symlinked `settings.json` is written through, not replaced). The token is never printed and never put on a command line or into Claude Code's config: the MCP server is registered with a `headersHelper` that reads the token file each time Claude Code connects, so the file has to stay where it is (a rotated token is picked up without re-running anything). Run the installer from a normal terminal: `claude mcp add-json` refuses to run inside a Claude Code session. `--uninstall` removes the MCP server only if this installer added it.

`--url` should be `https://`: plain `http://` is only accepted for `localhost`, `127.0.0.1` and `::1`, unless you pass `--allow-insecure-http` (the token then crosses the network in clear text).

With `--url` the installer also writes `~/.claude/commonbook/hint.json` (mode 600): the hint URL (`/hint` in place of `/mcp`) and the path of the token file, never the token itself.

### What the hook does

The hook (`hooks/commonbook_hint.py`, Python 3.9+, stdlib only) never blocks and always exits 0.

- **Every task prompt** (four words or more, not a slash command): it asks the server's `POST /hint` (at most 2 s) and puts the closest existing tools, skills, scripts and docs into the agent's context, as one quoted line each. Only hits with a cosine similarity of at least 0.40 (`COMMONBOOK_HINT_MIN_SIM`) count, and each hit is shown once per session. This keeps working after the agent has called `find_existing`: every new task in the session gets what exists for it.
- **A build prompt** ("write a script that…", "maak een skill voor…") also gets a reminder to call `find_existing` and `report_outcome`.
- **A new reusable file** (Write, or a shell `>`, `>>` or `tee` that creates a script, a `SKILL.md` or a file under `scripts/`, `tools/`, `bin/`, `skills/`, `hooks/` or `mcp/`) gets a reminder, once per file and at most three per session. Files under temp folders (`COMMONBOOK_HINT_TEMP_ROOTS`, default `/tmp:/var/tmp:/dev/shm`) and scratchpads never count, nor do redirects inside quotes (`ssh host 'cat > x'`) or paths the shell decides at run time.
- **No server, no answer or no `hint.json`**: a short plain hint, once per session.

`COMMONBOOK_HINT=0` switches it off. `COMMONBOOK_HINT_CONFIG` points at another `hint.json`.

### Checking the search: `commonbook-eval` and `GET /metrics`

`commonbook-eval --gold <tasks.tsv>` scores the search against your own gold set of tasks: recall, MRR, the share the
hook actually shows, and false alarms. With `--min-recall5` it is a gate before a deploy. `commonbook-sync --gold`
runs it after every change to the index and at least daily, and `GET /metrics` (Prometheus text, no token unless
`COMMONBOOK_METRICS_TOKEN_REQUIRED=1`, only counts and scores) exposes the latest run next to the searches and outcomes per agent. See
[evals/retrieval](evals/retrieval/README.md).

### `POST /hint`

The hook's endpoint, behind the same bearer tokens as `/mcp`: `{"intent": "...", "k": 1..5}` returns `{"notice", "hits": [{"kind", "name", "repo", "path", "web_url", "summary", "sim", "copies"}]}`. Each call is logged in the `searches` table with agent `<name>:hook`, next to the agents' own `find_existing` calls. The body is limited to 16 KiB and must be `application/json`; a request with an `Origin` header is refused (no browser uses this route). Search texts stay in your own Postgres and are deleted after `COMMONBOOK_SEARCH_RETENTION_DAYS` days (default 30, `0` keeps them; deleted searches stay counted in `/metrics`). See [SECURITY.md](SECURITY.md) for what a token can see and for the prompt-injection limits of indexed text.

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
