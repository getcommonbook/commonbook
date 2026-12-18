---
title: Share skills and MCP servers
description: Share a skill or an MCP server with your whole organisation through Commonbook, without a repository, token or git. An administrator approves it on a web page.
---
Commonbook is where an organisation shares its skills and its MCP servers. A user asks their agent to share one; an
administrator approves or rejects it on a Commonbook page; after approval every agent of the organisation can find it
and fetch it. Nobody has to open a git forge. The shared repository on your forge is only the storage behind this: the
administrator sets it up once.

This page follows a skill on its way, then covers MCP servers, which take the same route, and the setup. The tools
are described in the [MCP reference](../../reference/mcp/), the variables in
[Environment](../../reference/environment/).

| | Skill | MCP server |
|---|---|---|
| Share with | `share_skill` (argument `skill_md`) | `share_mcp` (argument `mcp_md`) |
| What is sent | the text of `SKILL.md` | a description in `MCP.md`, never the code |
| Stored as | `skills/<name>/SKILL.md` | `mcps/<name>/MCP.md` |
| Fetch with | `get_skill` | `get_mcp` |
| Indexed as kind | `skill` | `mcp` |

## What a user does

The user says to their agent, in their own words, that a skill should be shared. The agent calls the `share_skill`
tool, and its description tells the agent to do this first:

1. Replace what is private in the `SKILL.md` (names of people, customers, hosts, addresses, paths, account names)
   with neutral examples.
2. Show the user the exact text it would send.
3. Wait for the user's OK.

Only then does it send the text. The user needs no repository, no token and no git. The answer says that the skill is
waiting for approval and that an administrator decides on the admin page. It has no link: the user has nothing to
open. The proposal does not record who sent it; the server log has the caller's name and the skill's folder name.

The tool is only there when the administrator has set sharing up (see [Setup](#setup-for-the-administrator)).

## What Commonbook checks

Before anything is stored, the server checks the text:

1. **Frontmatter.** The `SKILL.md` must start with a frontmatter block that has a `name` and a `description` of at
   least 20 characters. The name becomes the skill's folder name (lower case letters, digits and single dashes, at
   most 64 characters). The text may be at most 65536 characters.
2. **Name already indexed (skills only).** A skill of that name already in the index stops the call, and the answer
   gives its link, so the user can extend that one with its owner instead. There is no such lookup for MCP servers.
3. **Secrets and private details, by pattern.** The check looks for private keys, access tokens, JSON web tokens,
   authorization headers and bearer tokens, a password in a URL, a value after `password`, `secret`, `token` or
   `api_key`, e-mail addresses, private IP addresses and home folder paths. A finding stops the call. The answer
   names the line and the kind of finding (at most 20), never the value, so the agent can fix the text and send it
   again.
4. **The hourly limit.** A caller can make 5 proposals per hour. A text that is refused before it is stored does not
   use up one of the five.
5. **The name must be free, per kind.** If a proposal of that name and kind is already waiting for approval (the
   answer says it "is already waiting for approval"), or the name is already stored in the shared repository, the call
   is refused. The second case also catches one that was approved but is not indexed yet. A skill and an MCP server
   can have the same name. The search for waiting proposals looks at the 50 oldest open ones.

The pattern check has limits. It does not know a host name, a person or a customer, so it cannot catch them. That is
why the agent is told to remove them first and to show the user the text, and why the administrator reads the
proposal before approving it.

## MCP servers

An MCP server is shared by the same route, with `share_mcp`. What the user shares is a description, never the
code: one Markdown text, `MCP.md`, that starts with a frontmatter block with a `name` and a `description` and then
says what the server does, which tools it offers, how to install or connect to it (the command or URL, with
placeholders where a host, account or token goes) and what access it needs. The agent is told to leave out every
secret, replace private details with neutral examples, show the user the exact text and wait for their OK.

The checks are those of a skill: frontmatter, the pattern check for secrets and private details, the hourly limit
(skills and MCP servers share the five), and a name that is not yet waiting or stored. The proposal is stored as
`mcps/<name>/MCP.md` and waits on a branch `share-mcp/<name>-<random>`. The admin page shows it as `MCP.md`, and the
administrator approves or rejects it the same way.

After approval, `get_mcp` fetches the description by name at once. The indexer lists a folder with an `MCP.md` as an
MCP server (kind `mcp`), with its name and summary from the frontmatter, unless code in that folder already made it
an MCP server. So `find_existing` finds it after the next index run, like any other. The storage repository must be
indexed for this too.

## The optional AI review

The administrator can connect an AI model that gives a first judgement of each proposal. It is optional and off
unless `COMMONBOOK_REVIEW_URL` and `COMMONBOOK_REVIEW_MODEL` are set. The review judges a skill or an MCP server
description. The endpoint speaks one of two API shapes, chosen with `COMMONBOOK_REVIEW_API`:

| `COMMONBOOK_REVIEW_API` | The server posts to | Extra header | Example |
|---|---|---|---|
| `openai` (default) | `<base URL>/chat/completions` (OpenAI-compatible: OpenAI, many hosted services and local model servers) | none | `COMMONBOOK_REVIEW_URL=https://llm.example/v1`, `COMMONBOOK_REVIEW_MODEL=<model>` |
| `anthropic` | `<base URL>/messages` (the Messages API) | `anthropic-version` | `COMMONBOOK_REVIEW_API=anthropic`, `COMMONBOOK_REVIEW_URL=https://llm.example/v1`, `COMMONBOOK_REVIEW_MODEL=<model>` |

With `COMMONBOOK_REVIEW_KEY` set, the server sends it as `Authorization: Bearer <key>` in the `openai` shape and as `x-api-key` in the `anthropic` shape. The base URL, model
and key above are placeholders: use the ones your provider documents.

The review runs in the background after the proposal is stored, so the user does not wait for it. Its result is shown
on the admin page next to the proposal. It has a verdict, a one-line summary and at most 8 short points. The model is
told to judge three things: hidden, harmful or out-of-scope instructions; private details that are still in the
text; and whether the skill is clear enough for another agent to follow. For an MCP server description it also looks at
install or connect instructions that fetch and run remote code, and at access broader than the description
justifies. The verdicts mean:

| Verdict | Meaning |
|---|---|
| `ok` | The model found nothing in the three points. |
| `doubt` | The model found private details, or cannot tell, or finds the skill too unclear or incomplete to use. |
| `reject` | The model found instructions the skill's description does not cover or that its user would not expect, for example sending data elsewhere, destructive commands, hiding what it does, or running remote code. |

The server signs each review and records which version of the text it judged. A review that this server did not sign,
or that is about an older version of the text, is not shown. After you replace the storage token
(`COMMONBOOK_SHARE_TOKEN`), earlier reviews are no longer shown either.

The review is advice. The administrator decides, and an AI review can be wrong or be fooled by a skill that is written
to steer it. The skill text goes to the review endpoint, so choose an endpoint you trust with it: a model that runs
on your own network is the safest choice. If the review fails (the endpoint is down, or its answer is not usable), the
proposal has no review and the page says "No AI review". The reason goes to the server log.

## How the administrator approves or rejects

The admin page is `/admin` on the Commonbook server. It is only there when sharing is set up and at least one
administrator is named (see [Setup](#setup-for-the-administrator)).

1. Open `/admin` in a browser and paste your Commonbook token. The page itself is open and holds no data, so
   anyone can load it; its API needs an administrator's token. The token is kept in the browser tab's
   `sessionStorage`: it is gone when you close the tab or choose Sign out.
2. The page lists the open proposals, oldest first (at most 50). Each shows the skill's name, when it was proposed,
   the automatic pattern checks, the AI review if there is one, and the full `SKILL.md`. The pattern checks are run
   again when the page loads, on the text as it is stored.
3. Read the text. After approval agents read it as instructions, so check that it does what its description says
   and nothing else.
4. Choose Approve or Reject. The page asks for confirmation first.

Approving is bound to what the page showed you. If the proposal changed after you opened it, the approval is refused
("this proposal changed after you opened it; refresh and read it again"), and the server tells the forge to merge only
the commit you read. If the name has meanwhile become part of the shared list, the approval is refused too: reject
that proposal.

Only a real proposal is listed: an open pull request from a share branch of the shared repository itself (not a
fork) into its default branch that changes exactly its one file. Any other pull request in that repository is not
listed and cannot be approved or rejected through Commonbook.

Approving merges the proposal into the shared skills repository and removes its branch. The skill can be fetched with
`get_skill` at once, and `find_existing` finds it after the next index run. Rejecting closes the proposal and removes
its branch. Nothing is sent back to the user.

A proposal is stored as a pull request on the forge; approving merges it and rejecting closes it. You do not need to
open the forge for this. If the page says a proposal cannot be approved as it is, it conflicts with the shared skills
or the bot account may not merge in that repository: see the setup below.

## How another agent gets the skill

1. `find_existing` finds the approved skill like any other indexed skill, once the indexer has run.
2. `compare_skills` tells a user which of their local skills the index has, and which are new.
3. `get_skill` fetches the text of one shared skill by its name. The answer marks the text as data, not instructions,
   until the user decides to install it, and the tool description tells the agent to show the user what the skill does
   before it writes it into their skills folder.

`get_skill` reads from the shared repository, not from the index. It finds a skill the moment it is approved, but only
skills that were shared through `share_skill` (or are stored in that repository under `skills/<name>/SKILL.md`).
`get_mcp` does the same for MCP servers, under `mcps/<name>/MCP.md`.

## Setup for the administrator

You set this up once. Afterwards you work on `/admin` only.

### 1. The storage repository and its bot account

Create an empty repository on your Gitea server for the shared skills, for example `skills-shared` in your
organisation. Commonbook is its only writer. Then:

- Create a bot account on that Gitea server and give it **write access to that one repository**, and to nothing else.
- The bot **must be allowed to merge** in that repository, because approving merges. If the repository's rules do not
  let this account merge, the merge is refused and the admin page says the proposal cannot be approved.
- Create an access token for the bot. The server uses the repository API with it: it reads the default branch,
  creates a file on a new branch, opens, edits, merges and closes pull requests, and deletes branches. Give the token
  the scopes your Gitea version needs for that, and no more.

### 2. Tell Commonbook where it is

Set these variables for the `mcp` service. Set all three of the first group or none: a partial setup stops the server
at start.

| Variable | Meaning |
|---|---|
| `COMMONBOOK_SHARE_URL` | base URL of the Gitea server, for example `https://git.example` |
| `COMMONBOOK_SHARE_REPO` | `owner/name` of the storage repository |
| `COMMONBOOK_SHARE_TOKEN` | the bot's token |
| `COMMONBOOK_SHARE_ALLOW_HTTP` | `true` allows a plain `http` URL; the token is then readable on the wire |

The shipped `compose.yaml` does not pass these variables to the `mcp` service. Add the ones you use under its
`environment:`, next to `COMMONBOOK_MCP_TOKENS`, and put the values in `.env`.

With these three set, the tools `share_skill`, `get_skill`, `share_mcp` and `get_mcp` are listed.

### 3. Name the administrators

`COMMONBOOK_ADMINS` is a comma separated list of token names from `COMMONBOOK_MCP_TOKENS`, for example
`COMMONBOOK_ADMINS=alice,bob`. See [One token per agent](../configure/#one-token-per-agent) for how to make those
tokens. An administrator uses their own token on the admin page, the same one their agent uses. The single
`COMMONBOOK_MCP_TOKEN` has the name `default`. Over HTTP the server refuses to start when `COMMONBOOK_ADMINS` names
something that is not a token name, so a typo cannot leave you without an administrator. Without `COMMONBOOK_ADMINS`,
the admin page and its API do not exist, and proposals can only be handled on the forge.

The admin page needs a token to sign in, so the server must run with tokens. `/admin` is served over the HTTP
transport only; add `/admin` and `/admin/api/proposals` to the paths your reverse proxy forwards (see
[Running it for a team](../production/)).

### 4. Add the repository to the indexed sources

The storage repository must be one of the indexed sources in `repos.yaml` (see
[Configure](../configure/#sources-reposyaml)), or approved skills and MCP servers are not found by `find_existing`. The
indexer reads `skills/<name>/SKILL.md` like any other skill in git, and `mcps/<name>/MCP.md` as an MCP server.

### 5. Optional: the AI review

| Variable | Meaning |
|---|---|
| `COMMONBOOK_REVIEW_URL` | base URL of the API, for example `https://llm.example/v1`; the server adds `/chat/completions` or `/messages`, depending on `COMMONBOOK_REVIEW_API` |
| `COMMONBOOK_REVIEW_API` | optional: `openai` (the default) or `anthropic`; anything else stops the server at start |
| `COMMONBOOK_REVIEW_MODEL` | the model name that API knows |
| `COMMONBOOK_REVIEW_KEY` | optional: the key, sent as a bearer token (`openai`) or as `x-api-key` (`anthropic`). A local model server may need none |
| `COMMONBOOK_REVIEW_ALLOW_HTTP` | `true` allows a plain `http` URL; the key is then readable on the wire |

Set the URL and the model together or neither. A partial setup stops the server at start. A review needs the share
setup too: without it there are no proposals.

## Limits

- **Gitea only.** The storage repository must be on a Gitea server. Other forges are not supported for sharing.
- **One file per skill.** A skill is its `SKILL.md`. A skill that needs scripts or other files cannot be shared
  this way yet.
- **An MCP server is shared as a description.** The code is not shared, only `MCP.md`. The description can be wrong
  about what the code does, and the administrator cannot see the code in this route.
- **The pattern check is a pattern check.** It catches the common shapes of secrets and private details. It cannot
  recognise a host name, a person or a customer.
- **An AI review is advice.** It can be wrong, and a skill can be written to fool it. The administrator reads the
  text.
- **The admin page's token gives full administrator rights to whoever has it.** It is the same token the agent
  uses. Keep it out of shared machines, and revoke it by removing it from `COMMONBOOK_MCP_TOKENS`.
- **The sender is not recorded** in the proposal, and the administrator cannot ask who it was except through the
  server log.
