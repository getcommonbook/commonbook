# Security Policy

Commonbook is a hobby project maintained on a best-effort basis. There is no SLA.

## Reporting a vulnerability

Please **do not open a public issue** for security problems.

Report privately via **GitHub's "Report a vulnerability" button** under the Security tab. If that is not available to
you, email **commonbook@rutjes.online**. Include:

- what is affected (version, component),
- steps to reproduce or a proof of concept,
- the impact as you see it.

## What to expect

- **Acknowledgement:** I aim for about 7 days, but this is a best-effort project run in spare time. Weeks without
  activity can happen. If you hear nothing after two weeks, write again through the other channel.
- **Assessment and fix:** best effort. Complex issues can take weeks. I will tell you if I cannot fix something.
- **Disclosure:** coordinated. Please give me up to 90 days before publishing details. Reporters are credited unless they prefer not.

## Supported versions

Only the latest release receives fixes.

## Scope

Vulnerabilities in Commonbook itself. Issues in third-party dependencies are best reported upstream. There is no bug bounty.

## Known limitations in v0.7

- **Static bearer tokens, no limit on how often an agent asks.** Use long random tokens (`openssl rand -hex 32`). The
  server refuses a `COMMONBOOK_MCP_TOKEN` under 32 characters, and so does `commonbook-mcp --hash-token`, but it cannot
  check a hash you made in another way. Put the MCP server behind a reverse proxy with TLS and, if it is reachable beyond
  one host, a firewall rule or rate limit. Revoking a token from the environment means removing it from the
  configuration and restarting the server; a token made on the admin page is revoked there, without a restart.
- **`/metrics` is open by default.** `GET /metrics` needs no token unless `COMMONBOOK_METRICS_TOKEN_REQUIRED=1`. It
  shows counts and scores, never a search text, but it names your agents (token names) with how much each searches, how
  many outcomes it reported, and how many hook hits were shown, used and held back. The default bind is `127.0.0.1`. When
  the server is reachable beyond localhost, set `COMMONBOOK_METRICS_TOKEN_REQUIRED=1` or block `/metrics` at the proxy.
- **Every token sees all indexed metadata.** There is no per-agent or per-team scoping. Any valid token can search
  everything the sync job indexed: names, summaries, paths and owners, also of what `index_found` takes from a private repository. Index
  only what every holder of a token may know exists. Per-agent tokens give you attribution and revocation, not
  access control. People who get into the portal see the same in its catalogue.
- **An open MCP registry can be read by any website.** With `COMMONBOOK_REGISTRY=open`, `/v0.1/servers` needs no token and
  has the header `Access-Control-Allow-Origin: *`, because GitHub asks for it. Everybody who can reach the server, and
  every website such a person visits, can read the names, descriptions, addresses and packages of the approved MCP
  servers. It is off by default; `token` keeps it behind a Commonbook token. The registry says what an administrator
  approved. It does not stop anybody from using another MCP server.
- **The check on secrets in a `server.json` looks at names and shapes.** A value in the place of a secret is refused, but a
  secret under an ordinary name or in the path of an address can pass. The administrator reads the file before approving
  it. Once approved, everybody who can read the registry can read it.
- **One database role.** The sync job and the MCP server share one Postgres role, which may change every table and the
  schema. The MCP server uses it to read the index, to write its own tables (searches, outcomes, tokens, people, settings)
  and to make those when they are missing. There is no role with fewer rights yet.
- **Indexed text is untrusted and can attempt prompt injection.** Names, summaries and paths come from your
  repositories. The MCP server marks its results as data, not instructions, and a search returns short quoted summaries
  instead of whole files, which reduces the risk. `get_skill` and `get_mcp` do return the whole text, of what an
  administrator approved into the shared repository. An agent can still be influenced by text it reads, so agents should
  treat results as data too.
- **Anyone who can push to a repository that `index_found` reads can put text in front of your agents.** Nobody approves
  what it finds, and it is off by default. A description in a
  `SKILL.md`, a README or a script header ends up in search results. Index repositories and organisations you trust,
  and list them with `include` instead of `"*"` when the organisation has many contributors or you do not control it.
- **Approved means: on the default branch of the shared repository.** Whoever can push to that branch can skip the
  administrator, so protect it.
- **No check says what a proposal does.** The automatic checks on the admin page look for known patterns, and the AI review
  can be wrong. The page names the scripts, the executable files and what an MCP server connects to or starts, but it can
  miss one. The administrator has to read every file.
- **The check for secrets in indexed items looks for known patterns.** An item with a hit is not indexed. A secret in a form
  the check does not know, or in another file of a found skill, is not noticed.
- **The skill gate is a lint, not a security boundary.** `skill-gate` checks that a skill is findable and well formed.
  Its security check looks for known patterns, so it does not stop a determined author. A person still has to read the
  pull request.

## What the Claude Code hook sends

On every task prompt of four words or more the hook sends the first 1000 characters of the prompt (fenced code
blocks removed) to `POST /hint`, with your bearer token, which names the agent, the least similarity a hit needs
(`COMMONBOOK_HINT_MIN_SIM`) and the version of the hook (12
characters of a hash of its own files; the server keeps the latest per token). Slash commands and text that starts with a
tag are not sent. The hook does not scan that text for
secrets. The server stores it as a search (time, agent name with `:hook`, the text, the top hits, and why a hint was
held back, if it was) and deletes it after
`COMMONBOOK_SEARCH_RETENTION_DAYS` days: default 30, `0` keeps it forever, `1` is the shortest. Anyone who can read the
database or a backup can read it. Turn the hook off with `COMMONBOOK_HINT=0` or `install.sh --uninstall`. Without a
`hint.json` (install without `--url`) it calls no server and shows only the plain hint. For reuse signals (`POST /signal`) it sends only the id of each hit it showed or that the agent
used (repository, kind, path), a 16-character sha256 prefix of the Claude Code session id, the tool family (`read`,
`bash`, `skill`, `webfetch`, `mcp` or `other`) and the seconds between showing and use. It never sends the tool's
input or output, file contents, paths outside the hit, or the session id itself, and the server refuses any field
outside that shape. When an installed copy of a shared skill is started, the hook sends the folder name of that shared
skill, and nothing when the skill is not a copy of a shared one or is on the user's skip list. To see whether a folder that a tool call names is a clone of a hit's repository, the hook reads the
remotes in its git config; it sends and stores nothing of them. Locally the hook keeps the hits it showed per session in `~/.claude/commonbook/state/` (mode
600, at most 20 hits, deleted after 24 hours); those are the same names, paths and links the agent already saw.
`COMMONBOOK_HINT_SIGNALS=0` turns the signals and that record off. Every 7 days the hook has the agent run the skills
scan, which sends the name, description and folder name of the local skills to `POST /skills/compare`, except those on
the user's skip list; `COMMONBOOK_HINT_SCAN_DAYS=0` stops it. The server answers
with digests of the shared skills of the same name, and the scan compares the local files with them on the machine itself.
It never changes a skill. No skill's text is sent without the user's yes. More in the docs:
`docs-site/src/content/docs/guides/claude-code.md`, section "What leaves your machine".

## Code scanning

GitHub scans the default branch and pull requests with CodeQL, except pull requests from forks. Why an alert was closed, with what we tested, is in
[docs/code-scanning.md](docs/code-scanning.md).

## Image scanning in CI

Every push builds the Docker image and scans it with Trivy (`image-scan` in `.github/workflows/ci.yml`). The job
fails on a fixable CRITICAL or HIGH finding (`ignore-unfixed`). Findings Debian marks as won't-fix are listed with a
reason in `.trivyignore` and reviewed by 2027-03-01. The pgvector image is scanned too, but only reported: its
findings come from upstream. The image build runs `apt-get upgrade` and removes pip, setuptools and wheel from the
system Python; the app runs from its own virtual environment.

## SBOMs

The `image-scan` job also writes a software bill of materials with Syft (a pinned container): one from the built image
(Debian packages, Python packages and Rust crates, as CycloneDX 1.6 and SPDX) and one from the lockfiles only
(`uv.lock`, `docs-site/bun.lock`), taken before any install step. Both are named `commonbook` and carry the commit as
version. Trivy scans the image SBOM again as a second check, with the same gate and `.trivyignore`. On GitHub the files
are kept as the `sbom` build artifact; on Gitea the job log lists the component counts. Attaching the SBOMs to releases
and to the published image is planned with the release workflow.
