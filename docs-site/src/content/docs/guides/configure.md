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

The sync checks the whole file before it asks a forge or removes anything. When the file has no sources, an unknown or
empty field or a wrong value, the cycle fails, the log says what to fix, and the index stays as it was.

:::caution
With [`index_found`](#what-the-index-takes), `include: ["*"]` indexes every repository the token can read, and anyone who
can push to one of them can put text in front of your agents. For an organisation you do not fully control, list the repositories you trust instead, for
example `include: ["platform-*", "tools"]`.
:::

Empty repositories are skipped. A repository is only read again when its head commit or `index_found` changed, so a cycle
without changes is quick.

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

## What the index takes

`index_found`, at the top of `repos.yaml`, decides what agents and people can find:

| `index_found` | The index holds |
|---|---|
| left out, or `[]` (default) | only the approved skills and MCP servers |
| `[skill, mcp]` | those, and every skill and MCP server found in the repositories of your sources |
| also `tool`, `doc` | those, and also scripts, or `README.md` files and Markdown under `docs/` |

```yaml
index_found: [skill, mcp]
sources:
  - type: github
    org: your-org
```

**Approved** is what stands in `skills/<name>` and `mcps/<name>` on the default branch of the
[shared repository](../share-skills/). Commonbook puts things there when an administrator approves them. Somebody who may
push to that branch can go around the approval, so protect it.

The sync must know which repository that is. It reads `COMMONBOOK_SHARE_URL` and `COMMONBOOK_SHARE_REPO`, which
`compose.yaml` passes on from `.env`, and the repository must be in one of the sources. A repository of the same name on
another forge never counts. If `COMMONBOOK_SHARE_URL` is not the address in the links Gitea makes, such as
`http://gitea:3000`, set `COMMONBOOK_SHARE_WEB_URL` to the address in the links, for the `mcp` service too. Without it the
sync fails and names the repository it did find.

A wrong or missing setting never empties the index. When a variable is missing or wrong, or no source has the repository, the
sync cycle fails, the log says what to fix, and what was approved stays in the search. If you have no shared repository,
say so with `COMMONBOOK_SHARE_REPO=none` and fill in `index_found`. With both `skill` and `mcp` in `index_found` you may
also leave the two variables out.

**Found** items are checked by nobody but the pattern check below. Every token finds all of them, also those from a
repository its owner cannot open.

A change takes effect at the next sync: what is no longer taken leaves the search, the index files and the cached copies,
also when a forge does not answer. It comes back when you add it again. Check the name when you change
`COMMONBOOK_SHARE_REPO`: Commonbook cannot tell a wrong name from a move when that repository exists too.

### Secrets

Commonbook looks for secrets in every item before it stores it: private keys, access tokens, JSON web tokens,
authorization headers, bearer tokens, passwords in a URL and values that look like a password or key. An item with one is
not indexed. The sync log names it in `index.refused`, never with the value:

```text
github.com/acme/tools: skills/deploy is not indexed, it holds a secret: skills/deploy/SKILL.md line 12: access token
```

Take the secret out of the file and replace it at its source, because it is still in the history of the repository. The
item comes back after the next commit. If it is only an example, write a placeholder such as `<your token>`, or a variable
such as `$PASSWORD` or `${TOKEN}`. These examples pass too: `user:password@` in a URL, `postgres:postgres@localhost` (the same word twice, on `localhost` or `127.0.0.1`) and
a token that is only a row of `x`. Others, such as `root:example@mongo`, keep the item out.

Private IP addresses, e-mail addresses and home folders do not keep an item out, because a skill for your own servers may
need them. `index.notes` says how many lines per repository have one.

The check knows patterns and cannot recognise every secret. It reads only the text that Commonbook indexes, so not the
other files in the folder of a skill.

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
(running totals in `hint_signal_totals`), and so do the hints that were held back (`search_held_totals`) and the counts of fetched and started items (`item_totals`). The sync log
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
