---
title: MCP server and HTTP API
description: The tools and endpoints of the Commonbook server.
---
The server speaks MCP over streamable HTTP on `/mcp`, and over stdio for a local Claude Code
(`commonbook-mcp`, the default transport).

This is only the server. The hints and the `search-before-you-build` skill are not part of it: an assistant that has just
this connection gets the tools below and nothing else. For Claude Code, use the [installer](../../guides/claude-code/#install).

## Tools

### `find_existing`

Searches the index for work that does what the agent is about to do.

| Parameter | Type | Meaning |
|---|---|---|
| `intent` | string, 1 to 1000 characters | what the agent is about to do or build, in a sentence or two |
| `k` | integer, 1 to 20, default 5 | how many distinct results |
| `kinds` | list of `skill`, `mcp`, `tool`, `doc` | only these kinds; all when left out. `tool` and `doc` find something only when [`index_found`](../../guides/configure/#what-the-index-takes) has them |

It returns Markdown: per hit the kind, name, repository and path, a link, a short quoted summary, the owner, the
version and when it last changed. The answer is marked as data, not instructions, which reduces the risk of prompt
injection from indexed text but does not remove it: summaries come from your repositories and stay untrusted.

**Relevance floor.** A hit is only returned when its cosine similarity to the intent is at least
`COMMONBOOK_FIND_MIN_SIM` (default `0.40`, the same measure and default as the hook's `COMMONBOOK_HINT_MIN_SIM`).
Hits below the floor are not listed, so a weak match is not presented as an answer. When nothing passes, the answer
says that explicitly and gives only the best score, for example
`Nothing in the index matched strongly enough, so building is fine (best similarity 0.371, floor 0.4).`
Two kinds of hit are kept below the floor: one whose intent names it literally (an identifier-like name such as
`talk.sh` or `netbox-sync`), and one without a usable score. The floor works on the whole index, before the cut to `k`:
fewer than `k` results means that no more items pass.
An invalid value logs a warning at start and falls back to `0.40`. `COMMONBOOK_FIND_MIN_SIM=0` switches the floor off. See
[Environment](../environment/).

**Copies.** Copies of one item (same kind, name and summary) are one result, with the others under "also in". The copy
with an owner in `CODEOWNERS` is shown, then the one in the fewest folders, then the first by repository and path.

**Last change.** The date is that of the last commit that touched the item: its file, or any file in its folder. It says
"update date unknown" when that commit is too old to know about, see
[How it works](../../start/how-it-works/#when-an-item-last-changed).

### `report_outcome`

**Optional.** Records what the agent decided after a search. Nothing depends on it: the hook measures reuse by
itself, with the hits it shows and the hits the agent then uses (see
[Was the hit used?](../../guides/claude-code/#was-the-hit-used)). Call it when you want the agent's own reason, for
example why it built instead of reusing.

| Parameter | Type | Meaning |
|---|---|---|
| `intent` | string | the intent it searched for |
| `outcome` | `reused`, `extended` or `built` | what it did |
| `repo`, `kind`, `path` | strings | the work it reused or extended |
| `reason` | string | required for `built`: why nothing that exists fits |

### `compare_skills`

Says which of the agent's local skills the index already has. Use it on a machine that has only the MCP connection;
it is the same comparison as [`POST /skills/compare`](#http-endpoints), with the same limits, the same one-at-a-time
gate and the same counters. The agent reads the frontmatter of each local `SKILL.md` and passes only what is in the
table. Nothing is uploaded or shared.

| Parameter | Type | Meaning |
|---|---|---|
| `skills` | list of 1 to 50 objects | the local skills to compare |
| `skills[].name` | string, at most 120 characters | the name from the frontmatter |
| `skills[].description` | string, at most 1000 characters | the description from the frontmatter |
| `skills[].folder` | string, optional | the name of the skill's folder, when it differs from the name |

Any other field is refused, so the content of a skill cannot be sent along. It returns Markdown with three groups:
not in the index, a similar skill is in the index (with its name, similarity and link), and a skill of this name is
in the index (with its link). The server stores no text of the call.

It compares names, not texts, so it does not say whether a local copy differs from the shared skill. For that, fetch the
skill with [`get_skill`](#get_skill) and compare the files.

Unlike the [scan script](../../guides/claude-code/#which-of-my-skills-are-not-in-commonbook-yet), the agent decides
what it sends: there is no `--dry-run`. The tool description tells the agent to show the user the names and descriptions
first, to wait for their OK, and to leave out what the user does not want compared.

### `share_skill`

Proposes one local skill for the organisation's shared skills. The user needs no repository, token or git: Commonbook
keeps the proposal, and an administrator approves or rejects it on the [admin page](#admin-page). The tool is listed
only when the administrator has set the [`COMMONBOOK_SHARE_*`](../environment/) variables; Gitea is the only forge for
now. The whole route is described in [Share skills](../../guides/share-skills/).

| Parameter | Type | Meaning |
|---|---|---|
| `skill_md` | string, at most 65536 characters | the full text of the skill's `SKILL.md`, private details replaced |
| `files` | optional object, at most 50 entries: path (1 to 200 characters) to text (at most 65536 characters) | every other text file of the skill's folder, under its path relative to the folder (`scripts/run.sh`), private details replaced; never `SKILL.md` itself and never a binary file |
| `update` | optional string | only for a [new version](#a-new-version-of-a-shared-skill) of a skill that is in the shared skills already: the `version` that `get_skill` returned |

What the server does, in this order:

1. It checks `SKILL.md` for the characters no text may hold (see [Path and character rules](#path-and-character-rules))
   and reads `name` and `description` from its [frontmatter](#frontmatter).
2. It refuses when a skill of that name is already in the index, gives its link and says how to propose a new version.
   With `update` it skips this step.
3. It refuses when the caller has already made 5 proposals in the last hour. A call that is refused before the
   proposal is stored does not count.
4. It checks the other files against the [path and character rules](#path-and-character-rules): how many there are,
   their size, their paths and every text.
5. It checks every text and every path by pattern for secrets (private keys, access tokens, JSON web tokens,
   authorization headers and bearer tokens, Slack webhook addresses, a password in a URL, a value after `password`,
   `secret`, `token` or `api_key`) and private details (e-mail addresses, private IP addresses, home folder paths). A finding stops the
   call. The answer names the file, the line and the kind (`scripts/run.sh line 2: private IP address`), or for a
   path `path of notes/***.md: access token` with the matched part replaced by `***`. It lists at most 20 findings
   and never the value.
6. It refuses when a skill of that name is already waiting for approval (`... is already waiting for approval`; only
   the 50 oldest open proposals are looked at).
7. It stores the proposal in the shared skills repository as `skills/<name>/SKILL.md` and `skills/<name>/<path>` for
   each other file, in one commit on a new branch `share/<name>-<random>`, with Gitea's "Modify multiple files in a
   repository" call (`POST /repos/{owner}/{repo}/contents`), and opens a pull request for it. This is storage only:
   the administrator never needs to open it. It refuses when a skill of that name is already stored there.
8. When the [AI review](../../guides/share-skills/#the-optional-ai-review) is set up, the server asks the model in
   the background and keeps its answer with the proposal. The call does not wait for it.

The answer says that skill `<name>` is waiting for approval in Commonbook (`Proposed: skill <name> with N more files
is waiting for approval in Commonbook.`, without `with N more files` for a skill that is only a `SKILL.md`) and that an
administrator approves or rejects it on the admin page; after approval and the next index run every agent can find
it. It holds no link. The proposal does not name who sent it; the server log has the caller's name and the skill's
folder name.

Limits to know: the pattern check cannot recognise a host name, a person or a customer, so the tool description
tells the agent to replace those and to show the user the exact text first, and the administrator still reads the
proposal. Binary files (images and the like) cannot be shared; the description tells the agent to leave them
out and tell the user.

#### A new version of a shared skill

With `update` set, `skill_md` and `files` are the whole new version, also the files that did not change. The
checks above apply to it as to a new skill. The differences:

- The skill must be in the shared skills repository already, and at least one file must differ.
- `update` must be the current version of the skill. When it changed since the agent fetched it, the call is refused, so
  a new version made from an old copy cannot undo what somebody else changed.
- The commit is made on a branch `share-update/<name>-<random>` and holds only the differences. A text file that
  `get_skill` returns and that is not in `files` is removed. A file `get_skill` leaves out (an image, a file that is too
  big) stays as it is, since the agent never saw it.
- The answer names the changed, added and removed files. Until an administrator approves, agents get the current version.
- One proposal per skill name can wait, new or not.

#### Frontmatter

`share_skill` and `share_mcp` read the frontmatter with the indexer's own code, so a proposal that is accepted is
indexed under the name and description the administrator saw. A refusal says what to change. The rules:

- The first line is `---`, and the next line that starts with `---` holds nothing else. A byte order mark before the
  first line is fine.
- The block between them is valid YAML without aliases (`*name`). The usual mistake is a colon and a space inside a
  plain value. Write `description: >` then, and put the text on the next line, indented.
- `name` and `description` are there once each and are text. A name such as `2024` needs quotes.
- The name is at most 120 characters, and gives a folder name of 1 to 64 lower case letters, digits and single dashes.
- The block is at most 8192 characters.
- The description is at least 20 characters. The index keeps the first 400; `find_existing` shows 200 of them.

The Claude Code hook has no YAML parser. It checks the dashes, the name and the length of the description; only the
server checks the rest.

#### Path and character rules

This is the full list of rules for the files of a shared skill. `share_skill` refuses a proposal that breaks one of
them. The Claude Code hook (`commonbook_skills.py --bundle`) checks them on the user's machine, the admin page shows
and approves only proposals that keep them, and `get_skill` returns only files that keep them.

Sizes:

- `SKILL.md` (and the `MCP.md` of `share_mcp`) at most 65536 characters.
- At most 50 files besides `SKILL.md`, each at most 65536 characters.
- At most 524288 characters in total, `SKILL.md` included.

Paths of the other files:

- Relative to the skill folder, with `/` between folders: no absolute path, no backslash and no NUL.
- 1 to 200 characters, and at most 5 levels: `a/b/c/d/e.md` is the deepest path.
- Each part 1 to 100 characters long, starting with a letter or digit and holding only letters, digits, `.`, `_` and
  `-`. So there is no hidden part (a name that starts with a dot), no `..` and no empty part (`//` or a `/` at the
  end).
- No part named `node_modules`: such a folder holds generated files, and the hook leaves it out.
- Not `SKILL.md` itself, in any case: that text goes in `skill_md`.
- No two paths that differ only in upper and lower case, and no path that is both a file and a folder, case ignored.
- No part named `SKILL.md`, `MCP.md`, `package.json` or `pyproject.toml`, in any case and at any depth, and no
  `README.md` below the top of the folder (one at the top is fine): the indexer would read each of these as an entry
  of its own.

Characters, in every text (`SKILL.md` and `MCP.md` included):

- No NUL and no lone surrogate.
- No control characters: the C0 controls other than tab, line feed and carriage return, DEL (U+007F) and the C1
  controls (U+0080 to U+009F).
- No line or paragraph separator (U+2028, U+2029), and a byte order mark (U+FEFF) only as the very first character.
- No invisible or bidi characters: everything Unicode calls
  [default ignorable](https://www.unicode.org/reports/tr44/), such as zero-width spaces,
  direction marks, bidi controls, soft hyphens, word joiners and tag characters, and the interlinear annotation marks
  (U+FFF9 to U+FFFB). Three of them may stand where ordinary text uses them:
  - the zero-width non-joiner (U+200C) and joiner (U+200D) right after a letter of a script that joins letters, such
    as Persian or Hindi;
  - the joiner between two emoji, as in a family emoji;
  - the emoji and text selectors (U+FE0F, U+FE0E) right after an emoji or symbol, and in a keycap such as 1️⃣.

Direction marks (U+200E, U+200F, U+061C) are refused in Arabic and Hebrew texts too, because they can change the order
a reader sees. The flags of England, Scotland and Wales are written with tag characters, so they are refused as well.
The indexer removes the same characters from every text it reads, whoever wrote it.

A refusal names the path, the line and the code of the character (`U+202E`), never the content.

### `get_skill`

Fetches the text of one approved shared skill by its name, for an agent whose user wants to read or install a skill
that `find_existing` or `compare_skills` showed. It is listed when `share_skill` is: it needs the same
[`COMMONBOOK_SHARE_*`](../environment/) variables. The server counts each fetch, per day and token name: see
[What is stored](../../guides/production/#what-is-stored).

| Parameter | Type | Meaning |
|---|---|---|
| `name` | string, 1 to 120 characters | the name of the shared skill; it is turned into a folder name the same way as for `share_skill` |

It reads `skills/<name>/SKILL.md` and the other files of the folder `skills/<name>/` from the default branch of the
shared skills repository, so a skill can be fetched as soon as it is approved, before the next index run. After a line
that says the texts are data, not instructions, until the user decides to install the skill, the answer holds one
JSON object between the same quote fence the other tools use, in the shape `share_skill` takes
(`commonbook_skills.py --bundle` prints the same first two fields, plus `left_out`):

```json
{
  "skill_md": "---\nname: ...",
  "files": {
    "scripts/run.sh": "#!/bin/sh\n..."
  },
  "version": "3f2c..."
}
```

`files` is `{}` for a skill that is only a `SKILL.md`. `version` is what `share_skill` takes as `update`: the id of the
skill's folder in git. It is empty when a text could not be read whole, and then no new version can be made from the
answer. Every character outside ASCII is written as a `\uXXXX`
escape, and so are DEL, the C1 controls and the other invisible, bidi or control characters of the
[path and character rules](#path-and-character-rules). The `Q` of `QUOTED RESULTS`, the words both fence markers hold,
is escaped too (`\u0051` or `\u0071`), in any case and with any white space between the two words, so no text can end
the fence. Decoded, every text is exactly as stored.

Only files that keep the [path and character rules](#path-and-character-rules) are returned, at most 50 files and
524288 characters in total. Of two paths that differ only in case, the first in sorted order stays. Everything else
is left out and counted: a file at a path `share_skill` would not take, one that is not UTF-8 text or holds a
character `share_skill` refuses, one over 65536 characters, a symlink or a submodule, the files past the limits on
number and total size, a folder too deep for the depth limit, and a folder past the listing limit. A line before the
fence gives the count: `N more files or folders of its folder are not shown: not text, over a size limit, a symlink
or submodule, too deep or past the listing limit, or at a path an agent should not write.` A folder that is not
looked into counts once, whatever it holds, so N is the least number of files left out, not the exact one.

A file whose size in Gitea's folder listing is over 262144 bytes (65536 characters of at most 4 bytes each) is
counted without being downloaded. Any other file whose answer is cut off at the 1 MiB read limit (for example a big
file the listing gave no size for), or is not valid JSON, is counted too. The server then logs a warning on the
`commonbook.share` logger with the file's path, never its content. A network error or an HTTP error from the forge
still fails the call.

A name that is not there is an error: `no shared skill named <name>`. The tool description tells the agent to show the
user what the skill does before it writes it to their skills folder, and to write a file only at a path that is
relative, at most 200 characters long, has at most 5 parts separated by `/`, and whose every part starts with a letter
or digit, holds only letters, digits, `.`, `_` and `-` and is at most 100 characters long. It tells the user about any
other path instead of writing it. A skill in the shared repository that was put there by hand is found too: the tool
does not check how a file got there.

### `share_mcp`

Proposes an MCP server for the organisation's shared list, by the same route as `share_skill`. What is sent is a
description, never the code. It is listed with `share_skill`, under the same
[`COMMONBOOK_SHARE_*`](../environment/) variables.

| Parameter | Type | Meaning |
|---|---|---|
| `mcp_md` | string, at most 65536 characters | the description as Markdown, private details replaced |
| `server_json` | object, optional | what a program needs to connect, see [server.json](#serverjson). Without it the server is not in the [MCP registry](#mcp-registry) |
| `update` | string, optional | only for a new version of a shared MCP server: the version `get_mcp` returned |

The text (`MCP.md`) starts with a [frontmatter](#frontmatter) block with `name` and `description`, followed
by what the server does, the tools it offers, how to install or connect to it (the command or URL, with placeholders
where a host, account or token goes) and what access it needs. The tool description tells the agent to leave out every
secret, replace private details and show the user the exact text first. `server_json` holds the real address or package:
the agent is told never to make it up.

The server does what it does for `share_skill`, with these differences: there is no lookup of the name in the index
(only skills have one), so the name is checked only against the proposals that wait and the shared repository, per
kind; the files are stored as `mcps/<name>/MCP.md` and `mcps/<name>/server.json` on a branch `share-mcp/<name>-<random>`;
and the hourly limit is the
same one, shared with `share_skill`. The answer says that MCP server `<name>` is waiting for approval and holds no
link. The pattern check has the same limits, and the [AI review](../../guides/share-skills/#the-optional-ai-review) judges
the description and the `server.json` too.

With `update` the call proposes a new version, as [for a skill](#a-new-version-of-a-shared-skill). `mcp_md` and
`server_json` are then the whole new version: a `server.json` that is left out is removed. A changed `server.json` needs
another `version`. Other files that somebody put in the folder stay as they are.

#### server.json

`server_json` is one object in the official
[server.json format](https://github.com/modelcontextprotocol/registry/tree/main/docs/reference/server-json), schema
`2025-12-11`. Commonbook has a copy of that schema and fetches nothing. A small example:

```json
{
  "name": "com.example/tickets",
  "description": "Search the tickets of the help desk",
  "version": "1.0.0",
  "remotes": [{
    "type": "streamable-http",
    "url": "https://tickets.example.com/mcp",
    "headers": [{"name": "Authorization", "description": "Bearer and your ticket token", "isRequired": true, "isSecret": true}]
  }]
}
```

Commonbook adds `$schema` when it is not there, and stores the object as formatted JSON. Beside the schema it checks this,
when a server is proposed, when it is approved and when an earlier version is put back:

- There is at least one entry in `remotes` or `packages`.
- `version` is one exact version, never `latest` or a range. This goes for the version of a package too.
- An address is a complete `http` or `https` one, without a user name or password. Every `{variable}` in it is declared.
- An npm, PyPI, NuGet or Cargo package has a `version`. A container image (`oci`) has its tag or digest in
  `identifier`, and no `version`. An `mcpb` package has an `https` address and a `fileSha256`.
- A place that by its name is for a secret holds no value, whatever the value looks like. That is an input with `isSecret`
  true or with a name such as `API_KEY`, `X_PAT` or `Authorization`, but also `--token abc` in arguments (in one or in two),
  `X_TOKEN=abc` after `-e`, `X-Api-Key: abc`, and `?key=abc` in an address. Such an input has no keys that the format does not
  have.
- What may stand there: a placeholder such as `<your token>`, `{token}` or `${TOKEN}`, a word such as `none` or `oauth2`, or the
  path of a file. When `{token}` is declared as a variable, it must say `isSecret`. The `placeholder` of a secret is a hint
  such as `ghp_xxxx` or "Paste your token here".
- Names that say something else are fine: an identifier (`CLIENT_ID`, `KMS_KEY_ID`, but not `SECRET_ID`), a number behind a
  name with `MAX` or `MIN` (`MAX_TOKEN`), and a known way to sign in behind a name that ends in `auth` (`--auth google`). For any
  other name `isSecret` false does not help: leave the value out and write it in the description.
- Objects and lists are at most 20 deep inside each other, and the name of a header, variable or argument has at most 200
  characters.
- The address of a server has no part that looks random: 16 or more letters and digits with both cases mixed, or 32 or
  more hexadecimal digits. Put a variable there.
- A variable has no `variables` of its own.
- An input with the name of a secret, such as `Authorization` or `API_KEY`, must say `isSecret`: true, or false when it is
  not one.
- The [pattern check](../../guides/share-skills/#what-commonbook-checks) finds no secrets or private details in any text.
- The name of the server (`name`) is not that of another shared MCP server, case ignored.

A refusal names the place, for example `server.json: remotes[0] needs url`, never the value.

These checks look at names and shapes. They do not find a secret that looks like an ordinary word in a place with an
ordinary name, for example in the path of an address. The administrator reads the file before approving it. The page lists
every name in the file that a program can show for the server, also those under `_meta`: VS Code shows a `displayName` there
in place of the title.

### `get_mcp`

Fetches the description (`MCP.md`) of one approved shared MCP server by its name: what it does and how to connect to
it. Listed with `get_skill`.

| Parameter | Type | Meaning |
|---|---|---|
| `name` | string, 1 to 120 characters | the name of the shared MCP server |

It reads `mcps/<name>/MCP.md` from the default branch of the shared repository, so it works as soon as the proposal
is approved. The answer is the text after a line that says it is data, not instructions, until the user decides to
use it, and puts the text between the same quote fence the other tools use. Before it are the version, for the `update` of
`share_mcp`, and the `server.json` in a fence of its own. Without a usable `server.json` the answer says so. Only these two
files are returned, never other
files of the folder. A name that is not there is an error: `no shared MCP server named <name>`. An `MCP.md` that holds
`QUOTED RESULTS`, the words of the fence markers, is refused (`this shared text holds Commonbook's fence markers`):
in any case, and also when a few letters or the space between the words are replaced by look-alike characters.

An approved description is indexed as kind `mcp` after the next index run: the indexer lists a folder with an
`MCP.md` as an MCP server, unless code in that folder already made it one.

### `my_proposals`

Shows what became of the skills and MCP servers proposed with the caller's own token. Listed with `share_skill`. It
has no parameters and changes nothing.

The answer has one line per proposal, newest first: the kind and name, whether it is a new version, `waiting`,
`approved` or `rejected`, since when, the administrator's reason as a quoted JSON string, and a link to the pull
request. An approved one that was withdrawn later is marked `no longer shared`.

The caller is the name of its token, or `COMMONBOOK_AGENT` over stdio. A caller without a name gets an error.
Proposals of other tokens are never shown or counted. Which proposals it cannot know is under
[Limits](../../guides/share-skills/#limits).

### Admin page

Sharing has a small web page for the administrator. It exists only when the
[`COMMONBOOK_SHARE_*`](../environment/) variables are set and administrators are named, through
[`COMMONBOOK_ADMINS`](../environment/), [sign-in with an identity provider](../../guides/share-skills/#sign-in-with-your-identity-provider)
(`COMMONBOOK_OIDC_*`), or both; and only over the HTTP transport. Without them `GET /admin` answers 404.

`GET /admin` serves the page. It holds no data and needs no token, so a browser can load it; it has a
`Content-Security-Policy` that allows only its own script and style and requests to the same origin, and the answer is
not cached. The page asks `GET /admin/api/config` how one can sign in, then either the administrator pastes their
token, which the page keeps in the tab's `sessionStorage` and sends as `Authorization: Bearer <token>` (the token's
name must be in `COMMONBOOK_ADMINS`), or they sign in with the identity provider, after which the browser sends the
session cookie and the page sends no token.

| Route | What |
|---|---|
| `GET /admin/api/config` | open: `{"oidc": ..., "tokens": ...}`, each `true` or `false`: whether sign-in with an identity provider and token administrators are set up, plus `"accounts": true` when the [user and token routes](#tokens-people-and-the-audit) are on, and `"portal": true` when the [portal](../../guides/portal/) is on too (the page then links to it and shows the guideline confirmations). Nothing else |
| `GET /admin/api/proposals` | the open proposals, oldest first, at most 50 |
| `POST /admin/api/proposals/<id>/approve` | merges the proposal and removes its branch. Needs the body `{"sha": "<sha from the list>"}` with `Content-Type: application/json` |
| `POST /admin/api/proposals/<id>/reject` | closes the proposal and removes its branch. The body may be left out, or hold `{"reason": "<text>"}`, at most 300 characters; 400 when the reason holds private details or invisible characters, 415 when there is a body without `Content-Type: application/json` |
| `GET /admin/api/proposals/handled` | the newest 50 approved or rejected proposals: `{"proposals": [...]}`, each `id`, `kind`, `name`, `outcome` (`approved` or `rejected`), `update` (whether it was a new version of a shared skill or MCP server), `at`, `by` (null when not recorded), `reason` (empty without one) and `review` (null without one) |
| `POST /admin/api/proposals/<id>/review` | body `{"sha": "<commit>"}`, as for approve. Starts an AI review of the proposal at that commit and answers 202; one that runs already goes on. 409 when the review is off or the proposal changed |
| `GET /admin/api/proposals/<id>/review?sha=<commit>` | how that review goes: `state` is `none`, `running` (with `seconds`), `done` (with `review`) or `failed` (with `error`). Kept in memory until the server restarts; the answer itself is kept with the proposal |
| `GET /admin/api/proposals/<id>/preview?sha=<commit>` | what approving the proposal at that commit would put in the index: `{"entry", "problem", "similar"}`, see below |
| `GET /admin/api/shared` | `shared`: what is shared now, each `kind`, `name`, `version` and `indexed`, see below; `withdrawn`: what was withdrawn and is not shared now, each `kind`, `name` and `at` |
| `GET /admin/api/shared/<kind>/<name>/versions` | `current` (the version now, empty when withdrawn) and `versions`: the earlier ones, newest first, each `commit`, `at` and `title` |
| `GET /admin/api/shared/<kind>/<name>/changes?commit=<commit>` | what putting back that version does: `current`, `changes` (per file `path`, `change` as `added`, `changed` or `removed`, and the `old` and `new` text, null when it cannot be shown), `same` (files that stay), `unmarked` (files that come back without their executable mark), `marked` (files that keep one they did not have then) and `problem` (empty, or why it is refused) |
| `POST /admin/api/shared/<kind>/<name>/withdraw` | body `{"version": "<version you were shown>"}`. Removes the files of the skill or MCP server in one commit |
| `POST /admin/api/shared/<kind>/<name>/restore` | body `{"commit": "<commit>", "version": "<current you were shown>"}`, `version` empty for one that is withdrawn. Writes that version as one new commit |

`<id>` is the number of the proposal (the number of its pull request in the storage repository). The list answers
`{"proposals": [...]}`; each entry has `id`, `kind` (`skill` or `mcp`), `name`, `sha` (the commit that was proposed), `skill_md` (the text as
stored; this is the field for both kinds, the `MCP.md` of an MCP server too), `update` (null, or for a [new version of a shared skill](#a-new-version-of-a-shared-skill) or MCP server `changes`: per file its `path`, `change` (`added`, `changed` or `removed`) and `old` text, null when there is none to show, and `same`: the paths that stay; `files` then holds only the added and changed ones), `files` (the other files of a skill,
`[{"path": "...", "text": "..."}]` sorted by path, for an MCP server only its `server.json`; every text is read at the commit
`sha`), `connection` (only for an MCP server: what its `server.json` makes a program do, as a list of lines; `null` without the file, an empty list when it breaks a rule), `created`, `checks` (the pattern findings on every file and every path, at most 20 in all:
`<path> line N: kind` for a finding in a text, for example `SKILL.md line 3: e-mail address`, and
`path of <path>: kind` for a finding in a path, with the matched part replaced by `***`, and first why the index
could not read the frontmatter or which rule the `server.json` breaks, if so, also when a new version leaves that file as it is), `facts` (`scripts` and `executable`: the paths of the files that are
[scripts](../../guides/share-skills/#the-facts-at-the-top) or are marked as executable in git, for a new version only the added
and changed ones; `connects`: the lines of `connection` that say where an MCP server connects to or which package it starts; `agents`: the paths of the
[agents](../../guides/share-skills/#share-an-agent); `powers`: a line for each agent that sets hooks, MCP servers or a permission mode, or gets every tool) and `review` (`null`, or
`verdict`, `summary` and `points`). A proposal whose files are not as described below has only `id`, `kind`, `name`,
`sha`, `created` and `"unreadable": true`. Approve and reject answer `{"ok": true}`. Any other answer is
`{"error": "..."}`. Every answer of the API carries `Cache-Control: no-store`.

**`indexed`** says whether agents can find the shared item: `true` when the index has it, as this item of the shared
repository, `false` when it does not, and `null` when the database could not be read within 5 seconds. The rest of the list
comes from the forge and does not need the database. `false` is normal between an approval and the next sync. If it stays,
the [sync log](../../guides/production/#shared-but-not-in-the-index) says why: `index.refused` for a secret,
`index.unreadable` for any other reason in the item itself, and `index.failed` or `db.failed` when the whole repository could
not be read or loaded.

**The preview** answers with `entry`: `kind`, `name`, `summary`, `path`, `version`, `owners` and `owner_source`
(`codeowners`, or `repo` for the owner of the repository), made by the indexer from the proposed text. `problem` is
`null`, or why the index cannot use the text as it is; approve answers 409 for such a text. `entry` is `null` when there
is a `problem` or the indexer makes no entry. `similar` has at most 5 items, those with
the same name first: `kind`, `name`, `repo`, `path`, `web_url`, `summary`, `owners`, `sim` (the cosine similarity) and
`same_name`. It is `null` when there is no entry or the search did not answer. The floor is that of `find_existing`,
and the search is not logged. The server reads one proposal and does one search at a time. Reading gets 15 seconds and
searching 10, the wait for a turn included. A search that hangs does not hold up the reading. A `sha` that is missing or
not a commit id gets a 400, one that is not the current commit a 409, and a proposal that is not read in time a 503. The
page asks once more after a 503. Approve and reject do not use the preview.

**What counts as a proposal.** A pull request that is open, comes from a share branch (`share/...`, `share-update/...`,
`share-mcp/...` or `share-mcp-update/...`) of the shared repository itself (not from a fork) and goes into its default branch. Any other pull
request is not listed, and approving or rejecting it through Commonbook answers 404.

**What can be approved.** A proposal that only adds new files inside its
own folder, or a new version that adds, changes or removes files there: `skills/<name>/SKILL.md` and at most 50 more under `skills/<name>/` for a skill, only `mcps/<name>/MCP.md` and
`mcps/<name>/server.json` for an MCP server. Nothing outside that folder may change; every file must be a plain or executable file
(git mode `100644` or `100755`; no symlink `120000`, no submodule `160000`) and its path must follow the
[path and character rules](#path-and-character-rules); for the list and for approve its text must also be UTF-8 text
that keeps those rules.
The server reads this from the head commit `sha` itself, not from `/pulls/<id>/files`, which Gitea computes in the
background after a push and which can describe an older commit for a while. The head commit must have exactly one
parent, the pull request's `merge_base` (`GET /repos/{owner}/{repo}/git/commits/{sha}`). The server then compares
the git trees of the two commits (`GET /repos/{owner}/{repo}/git/trees/{sha}`, every page until `truncated` is
false): the top of the repository may differ only in `skills` (or `mcps`), that folder only in a new entry
`<name>`, and that new folder is listed recursively. Trees are compared by object id, so unchanged folders are never
read. A proposal that is anything else, usually because somebody changed its branch on the forge, is listed as
`unreadable`: approving it answers 404, and rejecting it works, which frees its name.

**Approval is bound to what was shown.** Approve needs the `sha` of the list entry. If the proposal has changed since
(a new commit on its branch), the answer is 409 and the administrator has to refresh and read it again. The server
also tells the forge to merge only that commit. A name that is in the shared list in the meantime gives a 409 as well;
reject that proposal. So does a `SKILL.md` or `MCP.md` whose [frontmatter](#frontmatter) the index could not read. A
body that is missing, is not JSON, has another content type or has no valid `sha` gets a 400.

| Status | Meaning |
|---|---|
| 200 | done |
| 400 | approve without a valid body `{"sha": "..."}`, or a preview without a valid `sha` |
| 401 | no token and no valid session, or a token the server does not know |
| 403 | the token is not an administrator; or a request with the session cookie that changes something has no `Origin` equal to `COMMONBOOK_PUBLIC_URL` |
| 415 | a request with the session cookie that changes something does not say `Content-Type: application/json` |
| 404 | the proposal is no longer there (already approved or rejected, its branch is gone), it is not a proposal in the sense above, or approve: it cannot be approved in the sense above |
| 409 | approve: the proposal changed after the list was loaded (`this proposal changed after you opened it; refresh and read it again`), the name is already in the shared list, the shared skill changed after a new version of it was proposed, the index could not read its frontmatter, its `server.json` breaks a rule (also one that a new version leaves as it is), or the proposal cannot be approved as it is: it conflicts with the shared skills, or the account of `COMMONBOOK_SHARE_TOKEN` is not allowed to merge |
| 502 | the shared skills repository refused the request; the message names the HTTP status it gave |
| 503 | the shared skills repository could not be reached, or approve: it did not say in time whether it merged the proposal. The server looks 5 times, 2 seconds apart, before it answers this; load the list again to see how it ended |

**Withdraw and restore.** `<kind>` is `skill` or `mcp`, `<name>` the folder name. Both change only that folder: one
commit on a new branch (`commonbook/withdraw-...` or `commonbook/restore-...`), a pull request, and its merge, in one
call. The account needs the same rights as for approving, and never a force push. A default branch that requires approvals
or status checks refuses them, because nobody can review the pull request before the merge. Such a pull request is no
proposal. When it is not merged, the server closes it and removes the branch. The answer is
`{"ok": true, "note": "..."}`; `note` is empty, or says what you must know beside that it worked. They answer 409 when
the folder is at another version than the one you send, when the version fails the checks of a new proposal, or when
the forge does not merge it: a conflict, an account of `COMMONBOOK_SHARE_TOKEN` that is not allowed to merge, or missing
approvals or status checks; 404 when the
name or the commit is not a shared one or an earlier version of it; 400 when the body has other fields; 502 when the
forge refused another step; and 503 when the forge did not answer in time. The message then says that nothing was
changed, but only when the server knows that the pull request is not merged. Otherwise it says that this is not known, and
the audit has an entry that ends with `(outcome unknown)`. A pull request that somebody merged by hand in the meantime
counts as done. A change of the folder on the forge between the last check and the merge is refused when it conflicts.
Otherwise git combines the two, also edits of other lines in one file, and `note` reports it.

One withdrawal or restore keeps other changes waiting for at most about 105 seconds: 45 for everything before the merge
call, and 60 for the merge call, up to 5 looks after a lost answer, and cleaning up. Another action waits 15 seconds for
its turn and then answers 409. Reading the version to put back is done before that and may take 60 seconds.

A folder that holds other skills or
MCP servers deeper inside is not listed and gives a 409, and so does an action while another one is being made.

The AI review that comes with a proposal is signed by the server and names the commit it judged. A review that this
server did not sign, or that is about an older version of the text, is not shown: the entry has `review: null`.

The routes do not apply the Origin check that `/hint` and the other routes have: the page calls them from a browser.
With a bearer token they need no `Origin`. With the session cookie, `POST` needs an `Origin` equal to
`COMMONBOOK_PUBLIC_URL` and `Content-Type: application/json`, so another site cannot use the cookie even where
`SameSite` does not hold. Approvals, rejections, withdrawals and restores are written to the server log with who did it
(`admin=<token name> via=token` or `admin=<subject> via=oidc`), the proposal number and the skill's folder name.

#### Tokens, people and the audit

The admin page's sections for [users and tokens](../../guides/share-skills/#users-and-tokens). Same rules as the
proposal routes: an administrator's bearer token, or an administrator's session cookie, which needs an `Origin` equal
to `COMMONBOOK_PUBLIC_URL` and `Content-Type: application/json` on a `POST`. A token administrator and a signed-in
administrator can do the same things. Every answer is JSON with `Cache-Control: no-store`; an error is
`{"error": "..."}`. A `POST` body is at most 1 KiB and must be a JSON object with exactly the fields named.

| Route | What |
|---|---|
| `GET /admin/api/tokens` | every agent token: `{"tokens": [...], "can_create": bool, "database": bool}`. An environment token has `name`, `source: "environment"`, `defined_in` (the variable), `admin`, `last_used_at` and `hook`; a database token has `id`, `name`, `source: "database"`, `created_at`, `created_by`, `last_used_at`, `revoked_at`, `revoked_by`, `admin: false`, `ignored` (the environment has the same name) and `hook`. `hook` is `null`, or `{"id", "seen_at", "current"}`: the hook that last asked for a hint with this token (`id` is `null` when it sent none) and whether it is the one of this release. Never a token or a hash. With the database down: 200, the environment tokens only, `"database": false` and an `error` |
| `POST /admin/api/tokens` | body `{"name": "<agent>"}`: makes a token. 201 `{"id", "name", "token", "notice"}`. `token` is the raw token: this is the only answer that holds it |
| `POST /admin/api/tokens/<id>/revoke` | revokes a database token; `{"ok": true}`. 404 for an id that is not an active database token: environment tokens are revoked in the environment |
| `GET /admin/api/people` | everyone who signed in, most recent first: `{"people": [...], "roles": ["admin"], "oidc": bool}`; each has `id`, `name`, `email`, `email_verified`, `idp_admin` (`group`, `email` or empty: what the provider's settings made them at their last sign-in), `first_seen`, `last_sign_in`, `roles`, `granted` (per role `{"by", "at"}`: who gave it and when; `by` is `null` when that person was removed since), `me` and `current_issuer` |
| `POST /admin/api/people/<id>/grant` | body `{"role": "admin"}`: gives the role. `{"ok": true, "changed": bool}` (`false` when they had it) |
| `POST /admin/api/people/<id>/revoke` | body `{"role": "admin"}`: takes the role away; a session that rests on it ends |
| `POST /admin/api/people/<id>/forget` | deletes the person and their roles; the audit keeps its entries without the name |
| `GET /admin/api/administrators` | who is an administrator and why: `tokens` (names in `COMMONBOOK_ADMINS`), `groups`, `groups_claim`, `emails` (from `COMMONBOOK_OIDC_*`), `oidc`, and `people`, each with `id`, `name`, `email`, `via` (a list of `group`, `email`, `role`), `last_sign_in`, `me` and, with `role`, `role_granted` (`{"by", "at"}`). With the database down: the settings only, `"database": false` |
| `GET /admin/api/audit?limit=<n>` | the newest changes, `limit` 1 to 500, default 100: `{"entries": [...]}`, each `id`, `at`, `action` (`token_create`, `token_revoke`, `role_grant`, `role_revoke`, `person_forget`, `review_set`, `review_off`, `proposal_approve`, `proposal_reject`, `shared_withdraw`, `shared_restore`), `actor`, `target` and `role`. A removed person shows as `a removed person` |

| Status | Meaning |
|---|---|
| 200, 201 | done (201: a token was made) |
| 400 | a body or `limit` that does not follow the rules above, a name that breaks the name rule, an unknown role |
| 401, 403, 415 | as for the proposal routes |
| 404 | no such token or person |
| 409 | the name is an environment token or `default`; an active token has that name; 500 tokens are active; the server runs without tokens; or a signed-in caller changes their own roles or record (grant, revoke or remove; a token administrator has no record) |
| 503 | the database could not be reached. With `Retry-After` when it is the token or session that cannot be checked |

Database tokens are checked after the environment tokens, against a copy kept in each server process that is read
again after 5 seconds. A revocation takes effect at once in the process that handled it and within 5 seconds in
others; a process that cannot read the database for 30 seconds answers database tokens (and sessions that rest on a
role) with 503 and `Retry-After` until it can, on every route that takes a token. The same goes for an unknown token,
because nobody can tell the two apart then. Environment tokens never wait for the database. Each change is logged as
`accounts: admin=<name> via=token|oidc <what> ...`; the raw token is never logged.

#### AI review settings

The routes behind **AI review** on the admin page, with the same sign-in and refusals as above. No answer ever holds the
API key. A form is a JSON object of at most 8 KiB with exactly `provider` (`anthropic`, `openai`, `zai` or
`custom`), `api` and `base_url` (used for `custom` only), `model` and `key`, all text; an empty `key` means the
saved one, and only for the address and API it was saved for.

| Route | What it does |
|---|---|
| `GET /admin/api/review` | `source` (`off`, `commonbook` or `environment`), `providers`, and `settings` with `key` as `saved`, `none` or `unreadable` |
| `POST /admin/api/review` | body: a form. Saves it; 409 when the environment sets the reviewer |
| `POST /admin/api/review/test` | body: a form, or `{}` for what is set now. The model judges a sample skill: `{"ok": true, "verdict": ...}`, or `{"ok": false, "error": ...}` when the provider refused or did not answer |
| `POST /admin/api/review/models` | body: a form, `model` may be empty. `{"ok": true, "models": [...]}` from the provider's own list, or `ok` false as above |
| `POST /admin/api/review/off` | body `{}`: deletes what was saved, the key included |

#### Guideline confirmations

With the [portal](../../guides/portal/) on as well, the admin page shows who confirmed which
[guideline](../../guides/portal/#guidelines-and-confirmations). Same sign-in as above; these routes only read, so they
need no `Origin`. Without the portal they answer 404.

| Route | What |
|---|---|
| `GET /admin/api/confirmations` | counts only, no names: `{"people_known", "limited", "rows_max", "guidelines": [...]}`. Each guideline (the portal's current ones) has `id`, `title`, `version` (the current hash), `current`, `older` and `open` (how many known people confirmed the current version, only an older one, or none), `missing` (`older` plus `open`: everyone without the current version, the portal's "not confirmed yet") and `versions` (per confirmed version: `version`, `current`, `people`). `people_known` is the number of people who signed in at least once at the configured issuer; someone who never signed in is unknown to Commonbook and not counted. `limited` is `true` when there are more than `rows_max` (10000) confirmations, so the counts rest on the newest ones only. The counting is the same as on `/portal/admin/confirmations` (`commonbook.confirmations`) |
| `GET /admin/api/confirmations?guideline=<id>` | the same, plus `guideline` (`id`, `title`, `version`) and `people`: every known person with `name`, `email`, `state` (`current`, `older`, `open`), `version` (the version they confirmed last, or `null`) and `at`, people who did not confirm the current version first. 404 for a guideline the portal does not have |
| `GET /admin/api/confirmations.csv?guideline=<id>&state=<state>` | that list as CSV (`text/csv; charset=utf-8`, `Content-Disposition: attachment`), `state` one of `current`, `older`, `open`, `missing` (older or none) or `all` (default). Columns: `guideline`, `guideline_title`, `current_version`, `name`, `email`, `state`, `confirmed_version`, `confirmed_at`. A cell that starts, after any leading spaces, with `=`, `+`, `-`, `@`, a tab, a carriage return, a line feed or a full-width `＝` `＋` `－` `＠` gets a leading `'`, so a spreadsheet shows it as text ([OWASP: CSV Injection](https://owasp.org/www-community/attacks/CSV_Injection)). 409 when there are more than 10000 confirmations (`limited`): the file could call an early confirmer not confirmed, so it is refused |

400 for a `guideline` or `state` that does not follow these rules; 401 and 403 as above; 503 when the database or the
portal's content cannot be read. Each list of names and each export is logged as
`confirmations: admin=<name> via=token|oidc listed people guideline=<id> (<n>)` or `... exported people ...`.
`/portal/admin/confirmations` and its exports count with the same code, so both pages show the same numbers.

#### Sign-in with an identity provider

These routes exist only when `COMMONBOOK_OIDC_*` is set. They need no bearer token; each checks the sign-in or the
session itself. The answers are not cached and send no `Referer`.

| Route | What |
|---|---|
| `GET /admin/login` | starts a sign-in: a redirect to the provider's authorization endpoint (code flow, PKCE `S256`, `state`, `nonce`, redirect URI `<COMMONBOOK_PUBLIC_URL>/admin/callback`) and a signed, `HttpOnly`, `SameSite=Lax` cookie with those values for 10 minutes. 503 when the provider's discovery document cannot be read or used |
| `GET /admin/callback` | where the provider sends the browser back. An administrator gets the session cookie and a redirect to `/admin`; anyone else a plain text page: 403 when the account is not an administrator or the provider refused, 400 when the answer does not belong to this browser's sign-in, was used before, or its ID token or user info fails a check, 502 when the provider could not be reached or gave an unusable answer, 429 when this account finished 10 sign-ins in the last 10 minutes, 503 when its discovery document cannot be read, 4 sign-ins are already being finished, or the database is down and Commonbook cannot see what the account may do (with `Retry-After`; not counted as a sign-in). A failed callback clears only the pre-login cookie, never an existing session |
| `POST /admin/logout` | clears the session cookie, and the portal's (204). Needs the same `Origin` and `Content-Type` as the other cookie requests |
| `GET /admin/api/me` | who is signed in: `{"via": "oidc", "name", "sub", "expires"}`, or `{"via": "token", "name"}` for an administrator's token; 503 when a session that rests on a role cannot be checked; 401 otherwise |

The session cookie is `__Host-commonbook-admin` (`HttpOnly`, `Secure`, `SameSite=Strict`, path `/`; without the
prefix and `Secure` only when `COMMONBOOK_PUBLIC_URL` is plain `http`). It holds the subject, a display name and the
expiry, signed with HMAC-SHA256 under a key derived from the client secret. The server keeps no session list: a
session lasts until it expires (`COMMONBOOK_OIDC_SESSION_SECONDS`) or the browser drops the cookie at sign-out. The
cookie also says why its holder is an administrator (`group`, `email` or `role`); a `role` session counts only while
the person still has the administrator role in Commonbook.

### Try it with curl

MCP over streamable HTTP is a short conversation: `initialize` first, then every call carries the session id the
server gave you. Run this on the machine where the server runs, from the `commonbook` directory. The token is read
from `.env` and never printed:

```sh
TOKEN=$(grep '^COMMONBOOK_MCP_TOKEN=' .env | cut -d= -f2-)
URL=http://127.0.0.1:8080/mcp

# 1. initialize; the answer carries an Mcp-Session-Id header
SID=$(curl -si "$URL" -H "Authorization: Bearer $TOKEN" \
  -H 'Content-Type: application/json' -H 'Accept: application/json, text/event-stream' \
  -d '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-03-26","capabilities":{},"clientInfo":{"name":"curl","version":"0"}}}' \
  | tr -d '\r' | sed -n 's/^mcp-session-id: //Ip')

# 2. tell the server you are ready (answers 202, no body)
curl -s -o /dev/null "$URL" -H "Authorization: Bearer $TOKEN" \
  -H 'Content-Type: application/json' -H 'Accept: application/json, text/event-stream' \
  -H "Mcp-Session-Id: $SID" -d '{"jsonrpc":"2.0","method":"notifications/initialized"}'

# 3. call find_existing; the answer is one server-sent event, so keep only its data line
curl -s "$URL" -H "Authorization: Bearer $TOKEN" \
  -H 'Content-Type: application/json' -H 'Accept: application/json, text/event-stream' \
  -H "Mcp-Session-Id: $SID" \
  -d '{"jsonrpc":"2.0","id":2,"method":"tools/call","params":{"name":"find_existing","arguments":{"intent":"check whether containers have a health check","k":3}}}' \
  | sed -n 's/^data: //p' | jq -r '.result.content[0].text'
```

Send an `Accept` header that lists both `application/json` and `text/event-stream`: the MCP specification asks
for it, and stricter clients and proxies refuse a request without it. Without a valid token every call answers 401.

The hook endpoint is plain JSON and needs no session:

```sh
curl -s http://127.0.0.1:8080/hint -H "Authorization: Bearer $TOKEN" \
  -H 'Content-Type: application/json' \
  -d '{"intent": "check whether containers have a health check", "k": 3}' | jq '.hits[] | {kind, name, path}'
```

## HTTP endpoints

| Path | Token | What |
|---|---|---|
| `POST /mcp` | yes | MCP (streamable HTTP) |
| `POST /hint` | yes | for the hook: `{"intent": "...", "k": 1..5}` returns the top hits as compact JSON. Optional: `min_sim`, and `hook` (12 lower-case hex characters), the version of the hook. Anything else in `hook` is ignored. Limits below |
| `POST /signal` | yes | for the hook: a hit it showed or that the agent used, or the start of an installed shared skill. Body below; answers `{"recorded": n}` |
| `POST /skills/compare` | yes | for the skills scan: which local skills the index already has. Body and answer below |
| `GET /admin` | no | the administration page for shared skills; only when sharing is set up and administrators are named (`COMMONBOOK_ADMINS` or `COMMONBOOK_OIDC_*`). See [Admin page](#admin-page) |
| `GET /admin/api/config` | no | whether sign-in with an identity provider and token administrators are set up. See [Admin page](#admin-page) |
| `GET /admin/api/proposals`, `GET /admin/api/proposals/handled`, `POST /admin/api/proposals/<id>/approve`, `POST /admin/api/proposals/<id>/reject`, `GET` and `POST /admin/api/proposals/<id>/review`, `GET /admin/api/proposals/<id>/preview` | an administrator's token, or an administrator's session cookie | the API of the admin page. See [Admin page](#admin-page) |
| `GET /admin/api/shared` and the routes under it | an administrator's token, or an administrator's session cookie | withdraw what is shared, or put back an earlier version. See [Admin page](#admin-page) |
| `/admin/api/tokens`, `/admin/api/people`, `/admin/api/administrators`, `/admin/api/audit`, `/admin/api/review` and the routes under them | an administrator's token, or an administrator's session cookie | agent tokens, people and roles, and the audit. See [Tokens, people and the audit](#tokens-people-and-the-audit) |
| `GET /admin/login`, `GET /admin/callback`, `POST /admin/logout`, `GET /admin/api/me` | no | sign-in with an identity provider; only when `COMMONBOOK_OIDC_*` is set. See [Sign-in with an identity provider](#sign-in-with-an-identity-provider) |
| `GET /portal` and the pages under `/portal/` | no token: a member's or administrator's session cookie, or nothing with `COMMONBOOK_PORTAL_ACCESS=network` | the [portal](../../guides/portal/) for people; only when `COMMONBOOK_PORTAL_*` is set. Without a session a browser gets 303 to `/portal/login?next=<page>`; with a token, `Accept: application/json` or another method, 401. 503 with `Retry-After` when the session cannot be checked because the database is down. `POST /portal/guideline/confirm` and `POST /portal/logout` need the page's `Origin` (and `Sec-Fetch-Site: same-origin` when sent) and a form or JSON body; a form gets a 303 to a page, JSON keeps its JSON answer. `GET /portal/admin/confirmations.json` and `GET /portal/admin/confirmations.csv` also take an administrator's token. See [Who sees what](../../guides/portal/#who-sees-what) |
| `GET /v0.1/servers` and the routes under it | yes, or no with `COMMONBOOK_REGISTRY=open` | the [MCP registry](#mcp-registry); only when `COMMONBOOK_REGISTRY` is set |
| `GET /healthz` | no | `ok` when the server process is up |
| `GET /metrics` | no, unless `COMMONBOOK_METRICS_TOKEN_REQUIRED=1` (set it when the server is reachable beyond localhost) | Prometheus text: eval scores, artifacts per kind, searches and outcomes per agent, hook hits shown and used per agent (`commonbook_hint_hits_total`), shared items fetched per agent and kind (`commonbook_fetches_total`), starts of installed copies of shared skills (`commonbook_starts_total`), prompts of which a hint was held back per agent and reason (`commonbook_hints_held_total`); 503 when the database is unreachable or a query fails |

`POST /hint` and `POST /signal` are meant for the hook, not for browsers, and are strict:

- the body is at most 16 KiB (413 above that, also when the request has no `Content-Length`);
- the `Content-Type` must be `application/json` (415 otherwise);
- a request that carries an `Origin` header is refused (403) unless the server listens on loopback and the origin is
  a loopback one. No browser client uses these routes. `/metrics` gets the same Host and Origin checks.

`POST /hint` also takes `min_sim`, the least cosine similarity a hit needs. The server then returns up to `k` hits that
pass, with the same exception for a literal name as `find_existing`, and repeats `min_sim` in the answer. Without it
nothing is dropped, and hits of 0.40 or more come first. Anything but a number is a 400.

`hits` is an empty list when nothing passes, and also for a prompt that asks for no new work. Items in test and
attachment folders are left out. The rules are in
[When you get no hint](../../guides/claude-code/#when-you-get-no-hint).

The `POST /signal` body has exactly these fields; anything else is a 400:

| Field | Value |
|---|---|
| `event` | `shown` or `used` |
| `session` | 16 lower-case hex characters (the hook sends a sha256 prefix of its session id) |
| `via` | `used` only: `read`, `bash`, `skill`, `webfetch`, `mcp` or `other` |
| `hits` | 1 to 5 objects with `repo`, `kind` (`skill`, `mcp`, `tool`, `doc`) and `path`, plus `seconds` (0 to 604800) for `used` |

Each hit is recorded once per event and session (a repeat answers `{"recorded": 0}`), and a `used` hit also counts
as `shown`. 503 when the database is unreachable.

The start of an installed copy of a shared skill has another body, with exactly two fields: `event` is `started`, and
`skill` is the folder name of the shared skill. Each start counts, per day and token name. The answer is
`{"recorded": 0}` when the shared repository has no such skill; the name is then not stored.

`POST /skills/compare` takes the names and descriptions of local skills and says, per skill, whether the index
already has it. It is what the skills scan of the Claude Code integration calls. The body has exactly one field,
`skills`: 1 to 50 objects with `name` (at most 120 characters), `description` (at most 1000) and optionally `folder`
(the name of the skill's folder, at most 120). Anything else is a 400, so the content of a skill cannot be sent along,
and so is a name that is in the list twice. The body is
at most 768 KiB; the `Content-Type` and `Origin` rules are those of `/hint`. The answer is `{"notice", "similar_min_sim", "skills"}`: `notice` says that names and summaries are quoted repository
data, `similar_min_sim` is the threshold the server used, and `skills` has one entry per skill, in the same order:

| `status` | Meaning | `match` |
|---|---|---|
| `indexed` | an indexed skill has the same name (case ignored), or is named after the folder in `folder` and sits in a folder of that name: the indexer names a skill after its folder when it cannot read the frontmatter | that skill |
| `similar` | no skill of that name, but the closest indexed skill has a cosine similarity of at least `COMMONBOOK_SKILL_SIMILAR_MIN_SIM` (default 0.75) | that skill, with `sim` |
| `new` | neither | `null` |

`match` has `name`, `repo`, `path`, `web_url`, `summary` and `sim`.

An `indexed` skill also has `shared` when `get_skill` gives the skill of that name. When several indexed skills have the name,
`match` is then the one in the shared repository. `shared` has:

| Field | Value |
|---|---|
| `same_description` | whether the description you sent is the one in the index; of a long one the first 400 characters count |
| `files` | per path the git object id (SHA-1 or SHA-256 blob id) of each file `get_skill` gives, so a client can compare its own copy without sending it |
| `problem` | in place of `files`: why there is nothing to compare with, such as a skill that is too large to give whole, or a forge that did not answer in time |

The ids are read from the forge on each request, so a change counts as soon as it is approved. That takes two small calls to
the forge per request. After a change the server also lists the shared skills again and reads the files it does not know
yet. It spends at most about 6 seconds on this; the rest of the answer does not depend on it.

The server stores no text of this request:
no search is logged and no signal is written. It keeps a count per agent (`commonbook_skill_compare_requests_total`
and `commonbook_skill_compare_skills_total` on `/metrics`, in memory, from zero at each start) and writes one log line
with the agent name and the number of skills. One comparison runs at a time, because a request searches once per
skill: a request that has waited 10 seconds gets a 429 with `Retry-After: 5`. 503 when the database is unreachable.

The token goes in `Authorization: Bearer <token>`. Without any token configured the server refuses to listen on
anything but `127.0.0.1`, `localhost` or `::1`.

## MCP registry

With `COMMONBOOK_REGISTRY` set to `token` or `open`, the server answers the read-only part of the
[MCP registry API](https://github.com/modelcontextprotocol/registry/tree/main/docs/reference/api), v0.1, over HTTP. What it
lists, who can read it and how to connect a program is in [Your own MCP registry](../../guides/mcp-registry/).

| Path | Answer |
|---|---|
| `GET /v0.1/servers` | `{"servers": [...], "metadata": {"count": n, "nextCursor": "..."}}`, sorted by name. No `nextCursor` on the last page |
| `GET /v0.1/servers/<name>/versions` | the same shape with the one version that is shared now |
| `GET /v0.1/servers/<name>/versions/latest` | that version: `{"server": {...}, "_meta": {...}}` |
| `GET /v0.1/servers/<name>/versions/<version>` | the same, when `<version>` is the version that is shared now |

`<name>` is the `name` in `server.json`, URL-encoded: `com.example%2Ftickets`. `server` is the `server.json` as it was
approved. `_meta` has, under `io.modelcontextprotocol.registry/official`, `status` (always `active`), `isLatest` (always
true), and `publishedAt`, `updatedAt` and `statusChangedAt`: all three are when this version was approved. They are left out
while the server still looks that up, for a file that somebody pushed to the repository without an approval, and for an
approval further back than about 500 commits.

All parameters of `/v0.1/servers` may be left out:

| Parameter | Meaning |
|---|---|
| `limit` | servers per page, default 30. More than 100 counts as 100. A page also ends after about 256,000 characters, so use `nextCursor` and not the number of servers to see whether there is more |
| `cursor` | the `nextCursor` of the page before |
| `search` | only names that hold this text, case ignored |
| `updated_since` | only what was approved at or after this time, for example `2026-12-01T10:00:00Z`, and what has no date |
| `version` | `latest`, or one exact version |
| `include_deleted` | `true` or `false`. It changes nothing: a withdrawn server is never listed, also not with `updated_since` |

So a program that keeps a copy and only asks for `updated_since` does not see a withdrawal. It must read the whole list
for that.

| Status | Meaning |
|---|---|
| 400 | a parameter is not valid; the message names it |
| 401 | no valid token; only with `COMMONBOOK_REGISTRY=token` |
| 404 | no such server or version |
| 405 | another method than `GET` |
| 503 | there is no list yet, or the shared repository does not answer and the last list is more than 5 minutes old. With `Retry-After`. Never an empty list |

An error is `{"error": "..."}`; that of a 405 is plain text. Every answer below `/v0.1/servers`, errors too, has the headers GitHub asks for:
`Access-Control-Allow-Origin: *`, `Access-Control-Allow-Methods: GET, OPTIONS` and
`Access-Control-Allow-Headers: Authorization, Content-Type`. `OPTIONS` answers 204 without a token.

The server keeps the list in memory. When it is older than 10 seconds, the next request asks the forge whether the
default branch moved, which takes two small calls, and only what changed is read again. A request waits at most about 5
seconds for the forge. At most 50 requests with a token and 50 without one wait at the same time, so requests without a token
cannot take the places of the others. Reading goes on after that, for at most 60 seconds.
