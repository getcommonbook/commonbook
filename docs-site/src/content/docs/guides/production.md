---
title: Running it for a team
description: Reach the server from other machines, safely.
---
The compose file publishes the MCP server on `127.0.0.1:8080` only. To let other machines and agents reach it:

1. **Put a reverse proxy with TLS in front of it** (Caddy, Traefik, nginx or your load balancer), and proxy
   `/mcp`, `/hint`, `/signal`, `/skills/compare`, `/healthz` and `/metrics` to port 8080. When you set up
   [skill sharing](../share-skills/), also proxy `/admin` and everything under `/admin/` (the page's API and, with
   [sign-in with your identity provider](../share-skills/#sign-in-with-your-identity-provider), `/admin/login`,
   `/admin/callback`, `/admin/logout` and `/admin/api/me`). When you set up the [portal](../portal/), also proxy
   `/portal` and everything under `/portal/`, and `/admin/callback` when people sign in to it. Pass the `Host` and
   `Origin` headers through unchanged, and set `COMMONBOOK_PUBLIC_URL` to the URL browsers use to reach the proxy.
   When you switch on the [MCP registry](../mcp-registry/), also proxy `/v0.1/servers` and everything under it, with `GET`
   and `OPTIONS`.
   Keep the security headers the portal sends; a proxy that adds its own `Content-Security-Policy` must not loosen it.

   **The proxy keeps its own access log, with the query of every request.** Commonbook hides the query of
   `/admin/callback` and of everything under `/portal` in its own log, but it cannot do that for the proxy. Two things
   then end up there that do not belong in a log: what people search for on the portal (`/portal/catalog?q=…`), next to
   their address, and the sign-in code (`/admin/callback?code=…&state=…`), which works once and only with the browser's
   PKCE verifier. Have the proxy log these paths without their query string (for example with a log format that uses the
   path instead of the full URI), or skip logging for them.
2. **Give every agent or team its own token** (see [Configure](../configure/#one-token-per-agent)), so outcomes are
   recorded per agent and you can revoke one without touching the others.
3. **Limit who can reach it.** Keep it on your internal network or VPN. `/healthz` answers without a token. So does
   `/metrics`, unless you protect it: see the next section.

## Metrics and who can read it

`GET /metrics` answers without a token by default, like `/healthz`. The server listens on `127.0.0.1` by default, so
on one machine that is fine. **When the server is reachable beyond localhost, set `COMMONBOOK_METRICS_TOKEN_REQUIRED=1`
in `.env`** (any valid token then works, so give your Prometheus its own), **or block `/metrics` at the proxy.**

What `/metrics` reveals to anyone who can read it:

- the names of your agent tokens (people, teams, bots), each with how many searches it ran, through the hook or the
  tool, how many outcomes it reported, how many shared items it fetched or started, and how many hook hits were shown, used and
  held back for it;
- how many artifacts of each kind are indexed;
- the latest eval scores, how many tasks the gold set holds and how many it missed.

It never shows a search text, a repository name, a path or a token. Counts per agent still say who uses the tool and
how much, so treat them as internal.

## Resources

On the reference install, with about 400 indexed items from 33 repositories, the three containers use about 1.5 GB of memory together:
`sync` about 750 MB, `mcp` about 700 MB (both hold the embedding model), Postgres under 100 MB. A search takes well
under 2 seconds on two CPU cores.

Run the eval in a one-off container, as shown in [Search quality](../search-quality/), not inside the running `mcp`
container: loading the models a second time there can push it over a memory limit.

## Backups

Back up the database. Only the index is rebuilt from git by the next sync. Everything else exists only in Postgres:
agent tokens made on the admin page, people and their roles, guideline confirmations, the AI review settings, the audit,
searches, reuse signals, fetches, starts and outcomes. [What is stored](#what-is-stored) has the whole list.

```sh
docker compose exec -T postgres pg_dump -U commonbook -Fc commonbook > commonbook.dump
```

## Change the embedding model

The index belongs to the models it was built with. With another `COMMONBOOK_DENSE_MODEL` or `COMMONBOOK_SPARSE_MODEL` the
sync fails with "database was built with", and a server that uses other models than the index refuses to search: agents
hear that Commonbook is unavailable, and the server log names both models. Set the old model again and it all works as
before.

To move to another model:

1. Back up the database, as above.
2. In `compose.yaml`, add `COMMONBOOK_DENSE_MODEL` with a model that
   [fastembed supports](https://qdrant.github.io/fastembed/examples/Supported_Models/) to the shared `environment:` at the
   top, so that `sync` and `mcp` both get it.
3. Drop the four tables of the index. Tokens, people, searches and the other tables stay.

   ```sh
   docker compose stop sync mcp
   docker compose exec postgres psql -U commonbook -d commonbook \
     -c 'DROP TABLE artifact_terms, artifacts, repos, cb_meta'
   docker compose up -d
   ```

The first sync cycle makes the tables again and embeds every item with the new model. It does not read unchanged
repositories again. Until it is done, searches fail or miss items.

Another model can give other similarities for the same texts. Check `COMMONBOOK_FIND_MIN_SIM`, `COMMONBOOK_RESCUE_SIM`,
`COMMONBOOK_SKILL_SIMILAR_MIN_SIM` and the hook's `COMMONBOOK_HINT_MIN_SIM` with [your gold set](../search-quality/).

## Who sees what

- **Every valid token sees all indexed metadata.** There is no per-agent or per-team scoping: any token can search
  everything the sync job indexed. One token per agent gives you attribution and revocation, not access control.
  Index only what every token holder may know exists.
- **Search texts are visible to whoever can read the database.** Each search and hook call is stored with the name of
  the token that made it. Anyone with access to Postgres, or to a backup of it, can read what your agents asked.
  Treat the `pgdata` volume and its backups as sensitive.
- **The hook sends task text to the server.** With the Claude Code hook on, the first 1000 characters of each task
  prompt (code blocks removed) go to `/hint`, and are stored like any other search. The hook does not scan for secrets.
  Use `COMMONBOOK_HINT=0` where that is not acceptable, and `COMMONBOOK_SEARCH_RETENTION_DAYS` to keep it shorter (see
  [What leaves your machine](../claude-code/#what-leaves-your-machine)).
- **Indexed text is untrusted.** With `index_found`, anyone who can push to an indexed repository can put text in front of
  your agents.
  Commonbook marks hits as data and shows short quoted summaries, which reduces the risk of prompt injection and does
  not remove it. List trusted repositories with `include` instead of `"*"` for organisations you do not control.
- **The sync container holds the forge tokens of `repos.yaml`; the MCP server does not.** The MCP server does hold the
  token of the shared repository (`COMMONBOOK_SHARE_TOKEN`, with write access) when you set up
  [skill sharing](../share-skills/), and the read token of the content repository when the [portal](../portal/) has one.
  The containers run with all capabilities
  dropped, no privilege gain and a read-only root filesystem.

## The sync log

Before a cycle asks any forge, it takes out of the database what your settings no longer allow. If there was something, a
line with `"event": "removed"` says how many repositories (`dropped`) and other items (`items`) went, and names in
`refused` each older item that holds a secret.

The `sync` container prints one JSON line per cycle (`docker compose logs sync`). The `index` and `db` parts list
what happened, including:

- `failed`: repositories that could not be read (`index.failed`) or loaded (`db.failed`), each with the reason. One
  failing repository does not stop the others; it is retried next cycle. Forge tokens are redacted from these lines.
  A source whose repositories could not be listed is here too, by its type, address and owner. Its repositories stay in
  the index as they were, and the other sources go on. Only when no source can be listed does the whole cycle fail.
  A failing retention step is listed here too.
- `artifacts` (in `db`): the artifacts written to the database **in this cycle**, not the total. A cycle where no
  repository changed shows `"loaded": 0` and `"artifacts": 0`, for example right after a restart, even when the
  index holds hundreds of items. For the totals, read `index.kinds` (artifacts per kind, from the last index run) or
  `commonbook_artifacts` on `/metrics`.
- `loaded`, `unchanged` and `dropped` (in `db`): repositories written, left alone because their commit did not
  change, and removed because they left the configuration.
- `searches_pruned`, `signals_pruned` and `counts_pruned` (in `db`): how many old searches, reuse signals, and fetches and starts the
  retention deleted in this cycle; `null` when that failed. A cycle that failed (`"ok": false`) deletes them too and has
  these three as well.
- `kept` (in `index`): repositories whose rows from an older index version the database keeps after a failed
  reindex, because they were proven safe (see [Upgrading](../../project/upgrading/)). `state.json` names them too.
- `stale` (in `db`): the same repositories while the database serves those kept rows, and those that stay after
  `state.json` was lost (see below). They leave the list once they index successfully.
- `refused` (in `index`): items that are not indexed because they hold a secret, with the path, the line and the kind of
  secret, never the value. Every cycle lists them until the file is right (see [Configure](../configure/#secrets)).
- `unreadable` (in `index`): what could not be read as a skill or MCP server, with the path and never the text. Every cycle
  lists it until the file is right. That is each `SKILL.md`, and each `MCP.md` that sets a name or description, whose
  frontmatter (the block between the `---` lines at the top) cannot be read. In the shared repository it is also every
  other folder directly in `skills/` or `mcps/` that is not indexed. See [below](#frontmatter-that-cannot-be-read).
- `notes` (in `index`): plain lines about the run, such as a repository whose CODEOWNERS file was not read in full or
  whose lookups ran out of budget, so some artifacts show the repository owner instead of their CODEOWNERS owner (see
  [Configure](../configure/#codeowners)).

### Frontmatter that cannot be read

A file that was pushed straight to git, without a proposal, can have frontmatter that is not valid YAML. The usual cause is
a colon in a text without quotes: `description: Reads tickets in the service desk: search, open`. Commonbook does not guess
what was meant:

- A skill stays in the index under the name of its folder. Its summary is the first paragraph after the frontmatter, or
  empty.
- An MCP server is not in the index. The [list of shared items](../../reference/mcp/#admin-page) in the admin API says so
  with `"indexed": false`.

The sync log then has a line such as this one in `index.unreadable`:

```text
git.example/acme/shared: mcps/tickets/MCP.md line 3: the frontmatter cannot be read, so it is not indexed as an MCP server
```

Put the text between double quotes, or write `description: >` and put the text on the next line, indented. The line goes
away in the first cycle after that commit. The first `---` must be the very start of the file: when the log names the line
with that `---`, remove the empty lines or spaces before it. Without a line number, the closing `---` is missing, the block is no list of
fields, or the block (64 KB) or the file (500 KB) is too long.

### Shared but not in the index

In the shared repository, every folder directly in `skills/` or `mcps/` that a cycle did not index has a line that says why,
also when the [list of shared items](../../reference/mcp/#admin-page) leaves it out. A secret is in `index.refused`,
frontmatter that cannot be read in `index.unreadable`, and these are there too:

```text
git.example/acme/shared: mcps/tickets is not indexed: its MCP.md has no frontmatter with both a name and a description
git.example/acme/shared: skills/team is not indexed: it has no SKILL.md; skills/team/one/SKILL.md must be skills/one/SKILL.md
```

| The line says | What to do |
|---|---|
| `its MCP.md has no frontmatter with both a name and a description` | add the one that is missing, or write it as plain text |
| `its skill.md must be called SKILL.md, with exactly these capitals` (or `MCP.md`) | rename the file |
| `it has no SKILL.md` or `it has no MCP.md` | add the file at the top of that folder, or remove the folder |
| `... must be skills/one/SKILL.md` (or `mcps/...`) | move the whole folder of that file: a skill sits directly in `skills/`, an MCP server directly in `mcps/` |
| `a symbolic link, and those are not followed` | put the file or folder itself there |
| `it is a git submodule, and those are not read` | put the files themselves there |
| `a folder with this name is never read` | rename the folder: `node_modules`, or a name that starts with a dot |

A folder that only groups skills or MCP servers has no line when `index_found` puts one of those in the index.

When the whole repository could not be read or loaded, the reason is in `index.failed` or `db.failed` instead. In other
repositories an `MCP.md` without frontmatter is an ordinary document, and nothing is reported.

### What the job repairs itself

The job repairs its own files. A cached clone that git cannot update, for example after a run that was stopped
half-way, is made again. It removes only copies and index files that it can tell it made. When another folder stands in the
place of a clone, that repository fails and the log says so. A `state.json` that is missing or cannot be read counts as empty, so the next cycle reads every
repository again. A repository that cannot be read in that cycle, for example because its source is down, stays in search
until it can be read or its source no longer lists it. Only rows from before index format 3 are removed.

One case needs you. When `state.json` was lost and a repository was removed or made private before the next cycle,
nobody can tell which source it came from. It then stays in search until a cycle in which every source answers. `stale`
names it. If a source that is down will not come back, remove it from `repos.yaml`: the next cycle in which all the
other sources answer removes what no source lists, the repositories of the removed source too.

## When the database is down

The server keeps running and works again by itself when the database is back.

| Who asks | What they get |
|---|---|
| An agent with a token from the environment | the tools answer that Commonbook is unavailable; `/hint`, `/signal` and `/metrics` answer 503 |
| An agent with a token made on the admin page | the same for up to 30 seconds, from the copy of the tokens each server process keeps. After that, or right after a restart, 503 with `Retry-After`. Not 401: the token may well be fine |
| Someone signed in to the portal | the pages for up to 30 seconds, then a page that says the portal is unavailable (503 with `Retry-After`). Signing in again does not help and does not count towards the limit on sign-ins |
| An administrator by group or e-mail address | still signed in, on the portal's pages that need no database |
| An administrator by a role given in Commonbook | 503 after 30 seconds, like a portal member |
| Anyone, with `COMMONBOOK_PORTAL_ACCESS=network` | the portal's pages that need no database |
| A program that reads the [MCP registry](../mcp-registry/) | with `open` or a token from the environment, the list as usual: it comes from the forge. A token made on the admin page goes as in the second row |

An unknown or revoked token, and a person who was removed, are never let in because the database is down. As long as the
server cannot check them they get 503, and once it can they get the usual refusal.

The first request after a start waits at most 15 seconds for the database, and all requests wait together. After a
failed attempt the server tries again at most every 5 seconds, and requests wait at most 2 seconds for it.

The sync changes the database's tables only when something is missing, as after an upgrade. It waits at most 3 seconds
for the lock that needs. When a long query is in the way, that cycle fails and the next one tries again.

## Upgrading

Read [Upgrading](../../project/upgrading/) before you pull a new version: each new index format
triggers a one-time full reindex.

## What is stored

Everything lives in your own Postgres. What the server sends to others is under
[What leaves the server](#what-leaves-the-server).

| What | Contents | How long |
|---|---|---|
| Index | per repository the head commit; per artifact its kind, path, name, summary, owners, version, last change, link, the indexed text (at most 8000 characters) and the embedding | until the repository changes or disappears; rebuilt by the next sync |
| Searches | time, token name (`name:hook` for hook calls), the search text, the hits returned and the time taken. For a hook call also [why a hint was held back](../claude-code/#when-you-get-no-hint) and which hits | `COMMONBOOK_SEARCH_RETENTION_DAYS` days, default 30; `0` keeps them forever. Pruned searches stay counted per agent in `search_totals`, and held hints per agent and reason in `search_held_totals`, so `/metrics` never goes down |
| Reuse signals | time, token name, `shown` or `used`, a 16-character sha256 prefix of the Claude Code session id, the hit's repository, kind and path, and for `used` the tool family and the seconds since it was shown. No prompt or tool text | `COMMONBOOK_SEARCH_RETENTION_DAYS` days, like searches; pruned signals stay counted in `hint_signal_totals` |
| Fetches and starts (`item_counts`) | per day (UTC), token name and shared item: how often it was fetched with `get_skill` or `get_mcp`, and how often the hook saw an installed copy of it start. No text | `COMMONBOOK_SEARCH_RETENTION_DAYS` days, like searches; pruned counts stay counted per agent and kind in `item_totals` |
| Outcomes | time, token name, the search text, the work reused or extended, `reused`, `extended` or `built`, and the reason. Only when an agent calls the optional `report_outcome` | kept until you delete them (Commonbook never prunes them) |
| Eval runs | the scores and cases of the retrieval eval | kept |
| People (`people`) | for everyone who signed in with the identity provider: the issuer and subject (`sub`), the name and e-mail address the provider gave, whether the e-mail address is verified, whether the provider's groups or e-mail list made them an administrator, first and last sign-in. Only with [sign-in with your identity provider](../share-skills/#sign-in-with-your-identity-provider) | until an administrator removes the person |
| Roles (`person_roles`) | the roles given in Commonbook, with when and by whom | until taken away, or the person is removed |
| Guideline confirmations (`guideline_confirmations`) | with the [portal](../portal/): per person who confirmed a guideline, its id, the version (a hash) and when | until the person is removed |
| First seen and changed (`artifact_seen`) | with the portal: per indexed item a hash of its content and when it was first loaded and last changed, for the news. No personal data | kept |
| Agent tokens made on the admin page (`agent_tokens`) | the name, the sha256 of the token (never the token), when and by whom it was made and revoked, when it was last used | kept, also after revocation, for the list and the audit |
| Use of environment tokens (`env_token_usage`) | per token name, when it was last used | kept |
| Hook versions (`agent_hooks`) | per token name, the version of the Claude Code hook that last asked for a hint (12 characters of a hash of its files) and when | kept; only the latest per name |
| AI review (`review_settings`) | when [chosen on the admin page](../share-skills/#5-optional-the-ai-review): the provider, API, base URL, model, the API key (encrypted with a key derived from `COMMONBOOK_SHARE_TOKEN`), and when and by whom it was set | until it is turned off |
| Audit (`admin_audit`) | each token made or revoked, role given or taken away, person removed, proposal approved or rejected, shared item withdrawn or put back, and change of the AI review: when, by which token or person, and the target | kept; a removed person shows as "a removed person" |

The forge tokens are not stored in the database. `/metrics` exposes counts and scores per agent, never a search text.

The server log is not in the database, but it holds personal data too: with sign-in set up, it names people by the
provider's subject, as `sub=<subject>` for a refused sign-in and `admin=<subject>` for a sign-in and each admin
action. **Remove a person** does not touch the log. How long logs are kept is your choice: it is set where the
logs go (for example Docker's logging driver and its rotation, or your log collector).

### What leaves the server

There is no telemetry. The containers connect to:

- your forges, to read the repositories you list, and with [skill sharing](../share-skills/) or the
  [portal](../portal/) the repository you name there;
- Hugging Face, once, to download the embedding model;
- the provider of the [AI review](../share-skills/#5-optional-the-ai-review), only when you set one up. It gets the full
  text of each proposed skill or MCP server description. That can be a company outside your organisation, or a model on
  your own server;
- your identity provider, only with [sign-in](../share-skills/#sign-in-with-your-identity-provider) set up. It handles
  the sign-in and tells Commonbook who somebody is.

What Claude Code sends to your Commonbook server is on
[another page](../claude-code/#what-leaves-your-machine).

### Remove a person

On the admin page, under **People and roles**, open **More** in their row, choose **Remove person** and confirm. This deletes their
record, roles and guideline confirmations; the audit keeps its entries, without their name or e-mail address. The same through the API:
`POST /admin/api/people/<id>/forget` (see [Tokens, people and the audit](../../reference/mcp/#tokens-people-and-the-audit)).
Someone who signs in again is recorded again: to keep a person out, take them out of the client at your identity
provider. Searches, reuse signals, fetches, starts and outcomes are recorded per agent token, not per person, so they are not part of this; tokens the
person made stay until an administrator revokes them. A backup of the database still holds what was removed until
the backup itself is deleted, and the server log keeps its lines until it is rotated (see above).
