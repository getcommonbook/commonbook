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
   Keep the security headers the portal sends; a proxy that adds its own `Content-Security-Policy` must not loosen it.

   **The proxy's own access log records `/admin/callback?code=…&state=…`.** Commonbook hides that query in its own
   log, but a proxy logs the full request line. The code is single-use and only works with the browser's PKCE
   verifier, yet it does not belong in a log: log `/admin/callback` without its query string (for example a log
   format that uses the path instead of the full URI, or a rule that skips logging for that path), or keep the
   proxy's access logs only briefly.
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
  tool, how many outcomes it reported, and how many hook hits were shown and used for it;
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

Everything important is rebuilt from git. Postgres holds the index (rebuilt by the next sync) and the outcomes and
searches (not rebuilt). Back up the `pgdata` volume if you want to keep the measurements.

## Who sees what

- **Every valid token sees all indexed metadata.** There is no per-agent or per-team scoping: any token can search
  every repository the sync job reads. One token per agent gives you attribution and revocation, not access control.
  Index only what every token holder may know exists.
- **Search texts are visible to whoever can read the database.** Each search and hook call is stored with the name of
  the token that made it. Anyone with access to Postgres, or to a backup of it, can read what your agents asked.
  Treat the `pgdata` volume and its backups as sensitive.
- **The hook sends task text to the server.** With the Claude Code hook on, the first 1000 characters of each task
  prompt (code blocks removed) go to `/hint`, and are stored like any other search. The hook does not scan for secrets.
  Use `COMMONBOOK_HINT=0` where that is not acceptable, and `COMMONBOOK_SEARCH_RETENTION_DAYS` to keep it shorter (see
  [What leaves your machine](../claude-code/#what-leaves-your-machine)).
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
  A source whose repositories could not be listed is here too, by its type, address and owner. Its repositories stay in
  the index as they were, and the other sources go on. Only when no source can be listed does the whole cycle fail.
  A failing retention step is listed here too.
- `artifacts` (in `db`): the artifacts written to the database **in this cycle**, not the total. A cycle where no
  repository changed shows `"loaded": 0` and `"artifacts": 0`, for example right after a restart, even when the
  index holds hundreds of items. For the totals, read `index.kinds` (artifacts per kind, from the last index run) or
  `commonbook_artifacts` on `/metrics`.
- `loaded`, `unchanged` and `dropped` (in `db`): repositories written, left alone because their commit did not
  change, and removed because they left the configuration.
- `searches_pruned` (in `db`): how many old searches the retention deleted in this cycle; `null` when pruning failed.
- `kept` (in `index`): repositories whose rows from an older index version the database keeps after a failed
  reindex, because they were proven safe (see [Upgrading](../../project/upgrading/)). `state.json` names them too.
- `stale` (in `db`): the same repositories while the database serves those kept rows. They leave the list once they
  index successfully.
- `notes` (in `index`): plain lines about the run, such as a repository whose CODEOWNERS file was not read in full or
  whose lookups ran out of budget, so some artifacts show the repository owner instead of their CODEOWNERS owner (see
  [Configure](../configure/#codeowners)).

The job repairs its own files. A cached clone that git cannot update, for example after a run that was stopped
half-way, is made again. A `state.json` that cannot be read counts as empty, so the next cycle reads every repository
again.

## Upgrading

Read [Upgrading](../../project/upgrading/) before you pull a new version: each new index format (now 5)
triggers a one-time full reindex.

## What is stored

Everything lives in your own Postgres. Nothing is sent anywhere else.

| What | Contents | How long |
|---|---|---|
| Index | per repository the head commit; per artifact its kind, path, name, summary, owners, version, last change, link, the indexed text and the embedding | until the repository changes or disappears; rebuilt by the next sync |
| Searches | time, token name (`name:hook` for hook calls), the search text, the hits returned and the time taken | `COMMONBOOK_SEARCH_RETENTION_DAYS` days, default 30; `0` keeps them forever. Pruned searches stay counted per agent in `search_totals`, so `/metrics` never goes down |
| Reuse signals | time, token name, `shown` or `used`, a 16-character sha256 prefix of the Claude Code session id, the hit's repository, kind and path, and for `used` the tool family and the seconds since it was shown. No prompt or tool text | `COMMONBOOK_SEARCH_RETENTION_DAYS` days, like searches; pruned signals stay counted in `hint_signal_totals` |
| Outcomes | time, token name, the search text, the work reused or extended, `reused`, `extended` or `built`, and the reason. Only when an agent calls the optional `report_outcome` | kept until you delete them (Commonbook never prunes them) |
| Eval runs | the scores and cases of the retrieval eval | kept |
| People (`people`) | for everyone who signed in with the identity provider: the issuer and subject (`sub`), the name and e-mail address the provider gave, whether the e-mail address is verified, whether the provider's groups or e-mail list made them an administrator, first and last sign-in. Only with [sign-in with your identity provider](../share-skills/#sign-in-with-your-identity-provider) | until an administrator removes the person |
| Roles (`person_roles`) | the roles given in Commonbook, with when and by whom | until taken away, or the person is removed |
| Guideline confirmations (`guideline_confirmations`) | with the [portal](../portal/): per person who confirmed a guideline, its id, the version (a hash) and when | until the person is removed |
| First seen and changed (`artifact_seen`) | with the portal: per indexed item a hash of its content and when it was first loaded and last changed, for the news. No personal data | kept |
| Agent tokens made on the admin page (`agent_tokens`) | the name, the sha256 of the token (never the token), when and by whom it was made and revoked, when it was last used | kept, also after revocation, for the list and the audit |
| Use of environment tokens (`env_token_usage`) | per token name, when it was last used | kept |
| AI review (`review_settings`) | when [chosen on the admin page](../share-skills/#5-optional-the-ai-review): the provider, API, base URL, model, the API key (encrypted with a key derived from `COMMONBOOK_SHARE_TOKEN`), and when and by whom it was set | until it is turned off |
| Audit (`admin_audit`) | each token made or revoked, role given or taken away, person removed, proposal approved or rejected and change of the AI review: when, by which token or person, and the target | kept; a removed person shows as "a removed person" |

The forge tokens are not stored in the database. `/metrics` exposes counts and scores per agent, never a search text.

The server log is not in the database, but it holds personal data too: with sign-in set up, it names people by the
provider's subject, as `sub=<subject>` for a refused sign-in and `admin=<subject>` for a sign-in and each admin
action. **Remove a person** does not touch the log. How long logs are kept is your choice: it is set where the
logs go (for example Docker's logging driver and its rotation, or your log collector).

### Remove a person

On the admin page, under **People and roles**, open **More** in their row, choose **Remove person** and confirm. This deletes their
record, roles and guideline confirmations; the audit keeps its entries, without their name or e-mail address. The same through the API:
`POST /admin/api/people/<id>/forget` (see [Tokens, people and the audit](../../reference/mcp/#tokens-people-and-the-audit)).
Someone who signs in again is recorded again: to keep a person out, take them out of the client at your identity
provider. Searches and outcomes are recorded per agent token, not per person, so they are not part of this; tokens the
person made stay until an administrator revokes them. A backup of the database still holds what was removed until
the backup itself is deleted, and the server log keeps its lines until it is rotated (see above).
