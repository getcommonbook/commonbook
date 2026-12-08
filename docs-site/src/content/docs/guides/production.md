---
title: Running it for a team
description: Reach the server from other machines, safely.
---
The compose file publishes the MCP server on `127.0.0.1:8080` only. To let other machines and agents reach it:

1. **Put a reverse proxy with TLS in front of it** (Caddy, Traefik, nginx or your load balancer), and proxy
   `/mcp`, `/hint`, `/healthz` and `/metrics` to port 8080.
2. **Give every agent or team its own token** (see [Configure](../configure/#one-token-per-agent)), so outcomes are
   recorded per agent and you can revoke one without touching the others.
3. **Limit who can reach it.** Keep it on your internal network or VPN. `/healthz` and `/metrics` answer without a
   token; they carry no search texts or secrets, but there is no reason to expose them to the internet. Set
   `COMMONBOOK_METRICS_TOKEN_REQUIRED=1` to make `/metrics` ask for a token too.

## Resources

On the reference install, with about 400 indexed items from 33 repositories, the three containers use about 1.5 GB of memory together:
`sync` about 750 MB, `mcp` about 700 MB (both hold the embedding model), Postgres under 100 MB. A search takes well
under 2 seconds on two CPU cores.

Run the eval in a one-off container, as shown in [Search quality](../search-quality/), not inside the running `mcp`
container: loading the models a second time there can push it over a memory limit.

## Backups

Everything important is rebuilt from git. Postgres holds the index (rebuilt by the next sync) and the outcomes and
searches (not rebuilt). Back up the `pgdata` volume if you want to keep the measurements.

## Who sees what

- **Every valid token sees all indexed metadata.** There is no per-agent or per-team scoping: any token can search
  every repository the sync job reads. One token per agent gives you attribution and revocation, not access control.
  Index only what every token holder may know exists.
- **Search texts are visible to whoever can read the database.** Each search and hook call is stored with the name of
  the token that made it. Anyone with access to Postgres, or to a backup of it, can read what your agents asked.
  Treat the `pgdata` volume and its backups as sensitive.
- **The hook sends task text to the server.** With the Claude Code hook on, the first part of each task prompt (code blocks
  removed) goes to `/hint`, and is stored like any other search. Use `COMMONBOOK_HINT=0` where that is not acceptable.
- **Indexed text is untrusted.** Anyone who can push to an indexed repository can put text in front of your agents.
  Commonbook marks hits as data and shows short quoted summaries, which reduces the risk of prompt injection and does
  not remove it. List trusted repositories with `include` instead of `"*"` for organisations you do not control.
- **The sync container holds the forge tokens; the MCP server does not.** The containers run with all capabilities
  dropped, no privilege gain and a read-only root filesystem.

## The sync log

The `sync` container prints one JSON line per cycle (`docker compose logs sync`). The `index` and `db` parts list
what happened, including:

- `failed`: repositories that could not be read (`index.failed`) or loaded (`db.failed`), each with the reason. One
  failing repository does not stop the others; it is retried next cycle. Forge tokens are redacted from these lines.
  A failing retention step is listed here too.
- `searches_pruned` (in `db`): how many old searches the retention deleted in this cycle; `null` when pruning failed.
- `kept` (in `index`): repositories whose rows from an older index version the database keeps after a failed
  reindex, because they were proven safe (see [Upgrading](../../project/upgrading/)). `state.json` names them too.
- `stale` (in `db`): the same repositories while the database serves those kept rows. They leave the list once they
  index successfully.
- `notes` (in `index`): plain lines about the run, such as a repository whose CODEOWNERS lookups ran out of budget, so
  some artifacts show the repository owner instead of their CODEOWNERS owner (see [Configure](../configure/#codeowners)).

## Upgrading

Read [Upgrading](../../project/upgrading/) before you pull a new version: index format 3 triggers a one-time full
reindex.

## What is stored

Everything lives in your own Postgres. Nothing is sent anywhere else.

| What | Contents | How long |
|---|---|---|
| Index | per repository the head commit; per artifact its kind, path, name, summary, owners, version, last change, link, the indexed text and the embedding | until the repository changes or disappears; rebuilt by the next sync |
| Searches | time, token name (`name:hook` for hook calls), the search text, the hits returned and the time taken | `COMMONBOOK_SEARCH_RETENTION_DAYS` days, default 30; `0` keeps them forever. Pruned searches stay counted per agent in `search_totals`, so `/metrics` never goes down |
| Outcomes | time, token name, the search text, the work reused or extended, `reused`, `extended` or `built`, and the reason | kept until you delete them (Commonbook never prunes them) |
| Eval runs | the scores and cases of the retrieval eval | kept |

The forge tokens are not stored in the database. `/metrics` exposes counts and scores per agent, never a search text.
