---
title: Configure
description: repos.yaml, forge tokens and the settings you are most likely to change.
---
## Sources: `repos.yaml`

`repos.yaml` lists where your repositories live. Each source is one forge account or organisation.

```yaml
sources:
  - type: github
    org: your-org            # or user: your-name
    include: ["*"]
    exclude: ["*-archive", "sandbox-*"]
  - type: gitea
    url: https://gitea.example.com
    owner: your-team
    include: ["*"]
```

| Field | Applies to | Meaning |
|---|---|---|
| `type` | all | `github` or `gitea` |
| `org` / `user` | GitHub | the organisation, or a user account (a user account lists its public repositories) |
| `api` | GitHub | API base for GitHub Enterprise Server; default `https://api.github.com` |
| `url` | Gitea | the base URL of your Gitea |
| `owner` | Gitea | the user or organisation whose repositories to read |
| `include` / `exclude` | all | glob patterns on the repository name; `exclude` wins |
| `archived` | all | `true` to index archived repositories too; default off |
| `token_env` | all | read the token from this variable instead of `GITHUB_TOKEN` or `GITEA_TOKEN` |
| `allow_http` | all | `true` to accept a plain `http://` forge URL (and clone URLs); default off, see below |

:::caution
`include: ["*"]` indexes every repository the token can read, and anyone who can push to one of them can put text
in front of your agents. For an organisation you do not fully control, list the repositories you trust instead, for
example `include: ["platform-*", "tools"]`.
:::

Empty repositories are skipped. A repository is only read again when its head commit changed, so a cycle without
changes is quick.

Forge URLs must be `https://`. A token sent over plain `http` can be read on the wire, so a source whose `url` (or
`api`, or whose clone URLs) starts with `http://` is refused with an error that names the source. If you run a forge
on a trusted network without TLS, opt in for that source only:

```yaml
  - type: gitea
    url: http://gitea.internal:3000
    owner: your-team
    allow_http: true
```

Checkouts ignore symlinks: Commonbook clones with `core.symlinks=false`, so a symlink in a repository is a small
plain file and never followed. Content that only exists behind a symlink is not indexed.

A source with its own `token_env` needs that variable passed to the `sync` container: add it under
`services.sync.environment` in `compose.yaml`.

## CODEOWNERS

An artifact's owners come from the repository's CODEOWNERS file. GitHub and Gitea read that file differently, and
Commonbook follows the forge the repository is on:

| | GitHub | Gitea |
|---|---|---|
| Place, the first that exists | `.github/CODEOWNERS`, `CODEOWNERS`, `docs/CODEOWNERS` | `CODEOWNERS`, `docs/CODEOWNERS`, `.gitea/CODEOWNERS` |
| Pattern | as in `.gitignore`, but `docs/*` is one level only | a regular expression for the whole path, such as `docs/.*` |
| More than one line matches | the last one wins; without owners it means nobody | the owners of all of them |
| `!` before a pattern | no meaning | the line counts for every path that does not match |

Without a file in one of those places, Commonbook reads the one in the other forge's folder (`.gitea/` or
`.github/`), in that forge's way. That helps for a mirror. On Gitea, a pattern that starts with `*`, holds `/*` or ends
in `/` is read as on GitHub.

A skill or MCP server is owned by a rule for its folder: `/skills/foo/ @team` owns the skill in `skills/foo`. A rule
about files, such as `*.md` or `skills/*`, does not own it.

Commonbook never follows a symlink:

- Gitea takes the path a symlink points to as the text of the file, which nearly always means a file without rules. So
  does Commonbook, in the places Gitea reads. It does not look in the next place.
- GitHub does not document what it does with a `CODEOWNERS` that is a symlink. In `.github/` and for a repository on
  GitHub, Commonbook skips it and looks in the next place.

These limits apply:

- a line whose pattern is longer than 200 characters is skipped, and so is an expression Commonbook cannot read
  (look-around, back-references, options such as `(?i)`, or a very large repeat). A path longer than 1024 characters
  matches no line.
- only the last 500 rules are read, and a line keeps at most 10 owners.
- the sync log's `index.notes` says how many rules were not read or skipped.
- matching has a budget of 50 million pattern steps per repository. When it runs out, the remaining artifacts have
  unknown owners: the repository owner is shown instead, and the sync log's `index.notes` says so.

## Tokens

Commonbook only reads. Give it the smallest token that works:

- **GitHub:** a fine-grained token, *Repository access* limited to what you index, permission *Contents: read*
  (metadata read comes with it).
- **Gitea:** a token with the scope `read:repository`.

The tokens stay in the `sync` container. The MCP server never sees them.

## How often it syncs

Every 900 seconds by default. Change it in `.env`:

```sh
COMMONBOOK_SYNC_INTERVAL=600
```

## How long searches are kept

Search texts are stored in your Postgres so you can see what agents ask. Searches older than
`COMMONBOOK_SEARCH_RETENTION_DAYS` days (default `30`) are deleted on each sync cycle, also when a forge cannot be
reached or a load fails; `0` keeps them forever.
Deleted searches are first added to a per-agent running total (the `search_totals` table), so the search
counts in `/metrics` keep growing and never drop after a prune. The hook's reuse signals follow the same retention
(running totals in `hint_signal_totals`), and so do the hints that were held back (`search_held_totals`). The sync log
shows how many were deleted, as
`searches_pruned` (see [The sync log](../production/#the-sync-log)). Outcomes are not pruned.

## One token per agent

`COMMONBOOK_MCP_TOKEN` gives every client the identity `default`. To see searches and outcomes per agent or per
team, give each its own token and store only the hashes on the server:

```sh
# Write the token to a file outside the clone, readable only by you, so it can not end up in a commit.
install -d -m 700 ~/.commonbook
( umask 077; openssl rand -hex 32 > ~/.commonbook/alice.token )
docker compose run --rm -T --no-deps mcp commonbook-mcp --hash-token < ~/.commonbook/alice.token
```

Give `alice.token` to Alice over a private channel; the server only ever needs the hash.

Put the results in `.env` as a comma-separated list of `name:hash`; `compose.yaml` passes it to the `mcp` service.

```sh
COMMONBOOK_MCP_TOKENS=alice:3f9c...,ci-bot:a71e...
```

Every outcome is then recorded with the name of the token that reported it. All variables are listed in
[Environment](../../reference/environment/).

With the admin page set up, an administrator can also make and revoke agent tokens there, without changing `.env` or
restarting: see [Users and tokens](../share-skills/#users-and-tokens). Tokens in `.env` keep working next to those and
are the ones to use for administrators.
