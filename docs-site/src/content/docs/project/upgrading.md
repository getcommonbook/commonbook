---
title: Upgrading
description: What changes when you upgrade, and the one-time full reindex.
---
## From 0.8.1 to 0.9.0

1. Check out the tag `v0.9.0`, then run `docker compose build --pull` and `docker compose up -d`.
2. Run `integrations/claude-code/install.sh` again on every machine with the hook. The order does not matter. Until then the
   list of tokens on the admin page says that the hook is not the current one.
3. If the installer warns that LifeOS generates `settings.json`, follow [that part of the
   guide](../../guides/claude-code/).

The hook now reminds the agent once for each new component, so you see more reminders than before in a session that makes
several. The database stays the same.

## From 0.8.0 to 0.8.1

1. Check out the tag `v0.8.1`, then run `docker compose build --pull` and `docker compose up -d`.
2. Run `integrations/claude-code/install.sh` again on every machine with the hook. Until then the list of
   tokens on the admin page says that the hook is not the current one.
3. Run `python3 ~/.claude/commonbook/hooks/commonbook_skills.py` once on each of them, or wait for the weekly scan. From then
   on, starts of a copy that you adapted are counted too.

The database stays the same.

## From 0.7.0 to 0.8.0

1. Back up the database. For example:
   `docker compose exec -T postgres pg_dump -U commonbook -Fc commonbook > commonbook-0.7.0.dump`.
2. Check out the tag `v0.8.0`, then run `docker compose build --pull` and `docker compose up -d`.
3. Run `integrations/claude-code/install.sh` again on every machine with the hook. The order does not matter: an old hook
   works with the new server and a new hook with the old one. Until then the list of tokens on the admin page says that
   the hook is not the current one.
4. If you have your own portal repository, compare `faq/what-does-the-portal-store.md` and `connect/claude-code.md`
   in `integrations/portal-starter` with your copies, and take over the sentences about fetches and starts.

The MCP server makes the tables `item_counts` and `item_totals` when it opens the database. Version 0.7.0 ignores
them, so going back needs no change. The hook now also reads the git config of a folder that a tool call names, to see which repository it is a
clone of. It sends nothing of that config.

The hook reports one thing more: that an installed copy of a shared skill was started. It starts doing so after the next
skills scan, which finds out which of your skills are copies. An old server refuses that report, and nothing else changes.
`COMMONBOOK_HINT_SIGNALS=0` turns it off together with the other signals.

## From 0.6.0 to 0.7.0

1. Back up the database. For example:
   `docker compose exec -T postgres pg_dump -U commonbook -Fc commonbook > commonbook-0.6.0.dump`.
2. Check out the tag `v0.7.0`, then run `docker compose build --pull` and `docker compose up -d`.
3. Read `index.unreadable` in the sync log after the first cycle: `docker compose logs sync`. It names what people cannot
   find, or find without its description, because a file cannot be read.
   [Frontmatter that cannot be read](../../guides/production/#frontmatter-that-cannot-be-read) says how to repair it.
4. If you have your own portal repository, compare `connect/claude-code.md` and `faq/what-does-the-portal-store.md` in
   `integrations/portal-starter` with your copies, and take over what they say about the Claude Code hook.

Installed hooks and the tables of the database stay the same. The first sync reads every repository again, once. Search keeps
answering meanwhile.

The search in the portal can now find nothing. It uses the same limit as `find_existing`, `COMMONBOOK_FIND_MIN_SIM`. To show
a list for every question, as before, set it to `0`. That also removes the limit from `find_existing`.

## From 0.5.1 to 0.6.0

1. Back up the database. For example:
   `docker compose exec -T postgres pg_dump -U commonbook -Fc commonbook > commonbook-0.5.1.dump`.
2. Choose what the index takes, as described below. The first sync removes the rest.
3. If you changed `compose.yaml`, keep a copy and put your changes back after the checkout. The new file does not give the
   `mcp` service the `COMMONBOOK_SHARE_*` variables, `COMMONBOOK_ADMINS` or your sign-in and portal settings. Put
   `COMMONBOOK_SHARE_URL` and `COMMONBOOK_SHARE_REPO` in `.env`: the `sync` service gets them from there.
4. Check out the tag `v0.6.0`, then run `docker compose build --pull` and `docker compose up -d`.
5. Read the sync log after the first cycle: `docker compose logs sync`.

Installed hooks and the tables of the database stay the same. The first sync reads every repository again, once. Search keeps
answering meanwhile.

### Only what an administrator approved

Commonbook used to list every skill, MCP server, script and document it found in your repositories. From this version it
lists only the skills and MCP servers an administrator approved. The first sync after the upgrade removes the rest from the
search, the index files and the cached copies, also when a forge does not answer. You do not have to change the database.

Before you upgrade, choose one:

- **Only approved items.** Take the new `compose.yaml`, or give the `sync` service `COMMONBOOK_SHARE_URL` and
  `COMMONBOOK_SHARE_REPO`. Keep the shared repository in your sources. If that URL is not the address in the links Gitea
  makes, also set `COMMONBOOK_SHARE_WEB_URL` to that address, for the `sync` and the `mcp` service.
- **Everything, as before.** Put `index_found: [skill, mcp, tool, doc]` at the top of `repos.yaml`, or only the kinds you
  want. Without a shared repository, and without both `skill` and `mcp` in that list, also give the `sync` service
  `COMMONBOOK_SHARE_REPO=none`.

A field in `repos.yaml` that is unknown, empty or wrong is now an error too.

If you do neither, or a value is wrong, the sync fails and its log says what to fix. The index then stays as it was, so also
what nobody approved stays in the search until you fix it.

[What the index takes](../../guides/configure/#what-the-index-takes) has the details. If you run the retrieval eval, tasks
that expect something that is no longer listed become misses.

If you list only approved items, the skills scan can call a skill new that was listed before, and an agent can ask to share
it.

### Items with a secret

An item in which Commonbook finds a password, key or token is no longer indexed. Look at `index.refused` in the sync log
after the first sync: it names each one with its path and line. [Secrets](../../guides/configure/#secrets) says what to do.
When a repository cannot be read in that sync, Commonbook checks what it stored of its older items, and removes those with a
secret. It stored only the start of long files, so the rest is checked when the repository can be read again.

### MCP servers

Shared MCP servers keep working. They have no `server.json`, so they are not in the new
[MCP registry](../../guides/mcp-registry/) until somebody proposes a new version with one. The registry is off until you set
`COMMONBOOK_REGISTRY`.

If you go back to 0.5.1, reject waiting proposals of MCP servers with a `server.json` and new versions of MCP servers first:
that version cannot show them. It also lists everything it finds again, without the check for secrets.

## From 0.4.0 to 0.5.1

Skip the tag `v0.5.0`. It holds the code of 0.4.0.

1. Back up the database. For example:
   `docker compose exec -T postgres pg_dump -U commonbook -Fc commonbook > commonbook-0.4.0.dump`.
2. If you changed the embedding model, check that the server and the sync have the same `COMMONBOOK_DENSE_MODEL` and
   `COMMONBOOK_SPARSE_MODEL`. From this version the server refuses to search when its model is not that of the index.
3. Check out the tag `v0.5.1`, then run `docker compose build --pull` and `docker compose up -d`.

Installed hooks need no change. The tables of the database stay the same, so you can go back to 0.4.0. That version shows
the new audit entries with the word "token" in front of the name.

### Withdraw and put back

An administrator can now [withdraw what is shared, or put back an earlier version](../../guides/share-skills/). The bot
account needs no new rights. If the default branch of your storage repository requires approvals or status checks, the
forge refuses these two actions. Sharing and approving work as before.

### Calls to the admin API

A script that rejects proposals with a body must send `Content-Type: application/json` and a JSON object. Without a body
the call works as it did.

## From 0.3.0 to 0.4.0

1. Back up the database. For example:
   `docker compose exec -T postgres pg_dump -U commonbook -Fc commonbook > commonbook-0.3.0.dump`.
2. Check out the tag `v0.4.0`, then run `docker compose build --pull` and `docker compose up -d`.
3. Install the hook again on every machine that has it, as described below.

### Fewer hints

The server no longer gives a hint on a prompt that asks for no new work, and leaves out items from test and attachment
folders. This works for every hook that is already installed. What it holds back and how to turn it off is in
[When you get no hint](../../guides/claude-code/#when-you-get-no-hint). If your agents send each other messages, check in the
search log that they are recognised, and set `COMMONBOOK_HINT_AGENT_PREFIXES` if they are not.

The retrieval eval follows the same rules, so "shown by hook" and the false alarms can drop without a change in the search.

### One new column and one new table

The server makes the column `searches.held` and the table `search_held_totals` when it first opens the database. Version
0.3.0 ignores both, so you can go back. Held hints that 0.3.0 deletes after the retention are not added to
`commonbook_hints_held_total`.

### Install the hook once more

Install the hook again on every machine that has it, [as for 0.3.0](#install-the-hook-again). Its skills scan then also says
whether a local skill [differs from the shared version](../../guides/claude-code/#does-my-copy-differ-from-the-shared-version).

The order does not matter. An old hook works with the new server as it did. A new hook with a 0.3.0 server says
nothing about differences.

Files in a `node_modules` folder can no longer be shared, and `get_skill` no longer returns them. The hook
already left them out. Reject a waiting proposal that has such a file and have it proposed again.

## From 0.2.0 to 0.3.0

1. Back up the database. For example:
   `docker compose exec -T postgres pg_dump -U commonbook -Fc commonbook > commonbook-0.2.0.dump`.
2. Check out the tag `v0.3.0`, then run `docker compose build --pull` and `docker compose up -d`.
3. Install the hook again on every machine that has it, as described below.
4. With the skill gate, copy `skillgate.py` again.

### Install the hook again

Run `integrations/claude-code/install.sh` again on every machine with the hook, with the same `--url` and
`--token-file`. It installs the new hook, updates the entries in `settings.json` (or in `settings.local.json`, if you
moved them there) and changes the `PostToolUse` matcher. Run it from a normal terminal: it registers the MCP server
again, once, because older installs did not record which token file it uses, and that cannot be done inside a Claude
Code session.

Until then the old hook keeps working with the new server, and misses many uses of a hit. A new hook also works with a
0.2.0 server. The `--bundle` check of the old hook does not know the new
[character rules](../../reference/mcp/#path-and-character-rules).

### One new table and one new column

The server makes the table `agent_hooks` and the column `admin_audit.proposal` when it first opens the database. Version
0.2.0 ignores both, so you can go back. What the administrator sees is in [Which hook each agent runs](../../guides/share-skills/#which-hook-each-agent-runs).

### Copy the skill gate again

With the [skill gate](../../guides/skill-gate/) in a skills repository: copy `skillgate.py` to `.skillgate/` there. Pull
requests can then fail on files the old gate never read.

### The first sync reads everything again

The index format goes to 5. You do nothing by hand: the first sync after the upgrade reads every repository again, once.
Search keeps answering meanwhile. Afterwards:

- Each item shows [its own change date](../../start/how-it-works/#when-an-item-last-changed) and no longer the date of its
  repository. An item without a known date says so.
- Owners can change. On Gitea, `CODEOWNERS` is now read as Gitea reads it: regular expressions, and the file at the top
  before the one in `docs/`. On GitHub, `docs/*` no longer covers deeper folders. A rule for a skill's folder now owns
  the skill. Check the owners of a few skills after the first sync; the rules are in
  [CODEOWNERS](../../guides/configure/#codeowners).
- Skills and MCP servers can appear that were missed before: those named `build`, `dist`, `vendor` or `venv`, and MCP
  servers on `@modelcontextprotocol/server` or with a dependency such as `mcp (>=1.2,<2)`.

### Search quality scores can drop

The retrieval eval now scores what agents get, so recall, MRR and "shown by hook" can drop without a change in the
search. Look at a `--min-recall5` gate or an alert on `commonbook_eval_score` before you upgrade. See
[Search quality](../../guides/search-quality/).

## From 0.1.0 to 0.2.0

1. Back up the database. For example:
   `docker compose exec -T postgres pg_dump -U commonbook -Fc commonbook > commonbook-0.1.0.dump`.
2. Check out the tag `v0.2.0`, then run `docker compose build --pull` and `docker compose up -d`.
3. Run the SQL step under [To pgvector 1.0](#to-pgvector-10) once.
4. Run `integrations/claude-code/install.sh` again on every machine with the hook.

The first sync reads every repository again (see [To index format 4](#to-index-format-4)); search keeps answering
meanwhile. New tables are made at the first start. The portal, sharing skills, sign-in and the AI review stay off until
you set them up.

## To pgvector 1.0

The `postgres` image moves from pgvector 0.8.7 to 1.0.0. Your data stays, but the new image is built on Debian 13,
which ships a newer C library, and the extension inside the database is not updated by a new image. After you pull
and start the new image, PostgreSQL logs `database "commonbook" has a collation version mismatch` on every
connection until you run this once:

```sh
docker compose exec postgres psql -U commonbook -d commonbook \
  -c 'ALTER EXTENSION vector UPDATE' \
  -c 'REINDEX DATABASE commonbook' \
  -c 'ALTER DATABASE commonbook REFRESH COLLATION VERSION' \
  -c 'ALTER DATABASE postgres REFRESH COLLATION VERSION' \
  -c 'ALTER DATABASE template1 REFRESH COLLATION VERSION'
```

The reindex rebuilds the indexes on text columns, whose sort order can differ between the two C libraries. Searches
wait while it runs; on a small index that is seconds. Commonbook's own queries use no HNSW or IVFFlat index, so the
changed defaults in [pgvector 1.0](https://github.com/pgvector/pgvector#10) do not affect them. A new install needs
none of this.

## To index format 4

The index format changes to version 4. Nothing to do by hand: the first sync after you pull and rebuild reads every
repository again, as the [change to index format 3](#from-a-version-before-index-format-3) did. Afterwards a skill
folder is one entry: the scripts, documents and `README.md` files inside it no longer show up as `tool` or `doc`
entries of their own. A `SKILL.md` at the top of a repository does not do this to the rest of the repository: only
its top `README.md` belongs to the skill. Any file named `SKILL.md` counts, also a template without frontmatter, so
check for one in a folder such as `docs/` if documents go missing from search. See
[What it finds](../../start/how-it-works/#what-it-finds).

## Sharing skills with more than one file

Run `integrations/claude-code/install.sh` again on every machine with the hook. The old hook does not ask about a
skill with more files than its `SKILL.md`, and its skills scan marks such a skill as
`[more than one file: cannot be shared yet]`. The new hook asks about those skills too, and installs
`commonbook_skills.py --bundle`, which collects a skill's files for `share_skill`. More in
[Sharing the skills you make](../../guides/claude-code/#sharing-the-skills-you-make).

## Asking about skills to share

Run `integrations/claude-code/install.sh` again on every machine with the hook: it installs the new hook and scan
script and registers a `Stop` hook. From then on the agent asks about new skills, and at the end of the first turn it
runs the skills scan and asks which of your skills may be shared. The scan sends the names and descriptions of your
local skills to your Commonbook server. To keep it from doing so, set `COMMONBOOK_HINT_SCAN_DAYS=0` before you start
Claude Code. More in [Sharing the skills you make](../../guides/claude-code/#sharing-the-skills-you-make).

## Reuse signals

Run `integrations/claude-code/install.sh` again on every machine with the hook: it installs the new hook script and
registers a `PostToolUse` hook (matcher `Read|Bash|Skill|WebFetch|mcp__.*`) next to the existing two. Until then the
old hook keeps working and sends no signals. The MCP server creates the `hint_signals` and `hint_signal_totals` tables
when it first opens the database (and the sync job on its next cycle). What the signals hold is in
[Claude Code](../../guides/claude-code/#what-is-stored).

## From a version before index format 3

The security release changes the index format to version 3. Nothing to do by hand, but expect this on the first
sync after you pull and rebuild:

- **One full reindex.** The sync job notices that its saved state has another format, throws away the old index
  output and clones and reads every repository again. On a large organisation that takes as long as the very first
  sync, and the `sync` container uses the CPU and the embedding model for that time. Searches keep answering from
  the database in the meantime.
- **Symlinks are ignored.** Checkouts use `core.symlinks=false`, so a symlink in a repository is a plain file and its
  target is never read. An index written by an older version could hold text from outside a repository; the
  reindex removes it. Existing clones in the cache that were made without this setting are deleted and cloned again.
- **Plain `http://` forge URLs are refused.** Add `allow_http: true` to a source if its forge has no TLS and you accept
  that. See [Configure](../../guides/configure/).
- **Search texts are pruned.** Searches older than `COMMONBOOK_SEARCH_RETENTION_DAYS` days (default 30) are deleted
  after each sync cycle. If you want to keep everything, set it to `0` before you upgrade. Search counts in `/metrics`
  do not drop: deleted searches stay counted.
- **`/metrics` stays open by default.** Set `COMMONBOOK_METRICS_TOKEN_REQUIRED=1` to ask for a bearer token.
- **`/hint` is stricter.** It accepts at most 16 KiB of `application/json` and refuses requests with an `Origin`
  header. The hook installed by `install.sh` already complies; run the installer again to get the new hook.
- **Installer.** A non-loopback `http://` URL needs `--allow-insecure-http`.
- **Skill gate.** Repositories that use the template should copy the new `.skillgate/skillgate.py` and workflow. The
  workflow now owns `SKILLGATE_MIN_PASS`, and `allow_no_gain` in an eval file only counts with
  `SKILLGATE_ALLOW_NO_GAIN=1`.
- **A repository that fails its first reindex.** It keeps its old rows only when they are proven free of symlinked
  sources: its cached clone must still be at the commit those rows came from, and no symlink may sit among its
  artifacts' paths or CODEOWNERS locations. Otherwise it is absent from search until its next successful run. The sync
  log lists kept repositories under `index.kept` and `db.stale`.

In the sync log, a repository that fails to read or load is now listed under `failed` and does not stop the others,
and `searches_pruned` reports the retention. See [The sync log](../../guides/production/#the-sync-log).
